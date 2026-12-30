#!/usr/bin/env bash
# Runs INSIDE a VM as its normal user. The host's `setup-host-db.sh --add-vm` feeds it
# over SSH. It holds no secrets: the database login is already in
# ~/.config/agent-vm/db.env when it starts.
#
# It installs the `agent-db` command, proves with one real write that this VM can use
# the shared database, and then tells each agent about the database in the file that
# agent reads on every start.
#
# Usage: enroll-vm-db.sh [--rules] [VM_NAME]      (VM_NAME defaults to the hostname)
#   --rules   only refresh the command and what the agents are told, for a VM that has its login
set -euo pipefail

rules_only=0
if [[ ${1:-} == --rules ]]; then rules_only=1; shift; fi
vm=${1:-$(hostname)}
conf="$HOME/.config/agent-vm/db.env"
bin="$HOME/.local/bin/agent-db"

die() { echo "ERROR: $*" >&2; exit 1; }

[[ $vm =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "invalid VM name '$vm'"

# The command, without any login in it: it reads the one the host has sent. A release refreshes it with the rules.
install_command() {
mkdir -p "$(dirname "$bin")"
cat >"$bin" <<'EOF'
#!/usr/bin/env bash
# agent-db: the database that all agent VMs share; it runs on the host. Written by agent-vm-setup.
#
#   agent-db log [WORDS]           what was done on a topic: the last worklog entries that hold all these words
#   agent-db done PROJECT SUMMARY  adds an entry when a piece of work is done
#   agent-db claim NAME            NAME is yours from now on, or it says who has it (exit code 3)
#   agent-db --eval 'JAVASCRIPT'   anything else: this is mongosh, signed in
uri=$(sed -n 's/^AGENT_DB_URI=//p' "$HOME/.config/agent-vm/db.env" 2>/dev/null)
if [[ -z $uri ]]; then
  echo "agent-db: this VM has no login for the shared database. On the host, run: ./setup-host-db.sh --add-vm $(hostname)" >&2
  exit 1
fi
if [[ $1 != log && $1 != done && $1 != claim ]]; then exec mongosh "$uri" --quiet "$@"; fi

# What is said travels in the environment and never becomes part of the program.
export TODO=$1 WHO=${AGENT_NAME:-} FIRST=${2:-} REST="${*:3}"
if [[ -z $WHO ]]; then
  if [[ -n ${CLAUDECODE:-} ]]; then WHO=claude-code; elif [[ -n $(compgen -e CODEX_) ]]; then WHO=codex; else WHO=agent; fi
fi
if [[ $1 == done && -z $REST ]] || [[ $1 == claim && ( -z $FIRST || -n $REST ) ]]; then sed -n '2,8s/^# \{0,1\}//p' "$0" >&2; exit 1; fi
exec mongosh "$uri" --quiet --eval '
  const { TODO, WHO, FIRST, REST } = process.env, vm = os.hostname();
  const line = (text) => String(text ?? "").replace(/\s+/g, " ").trim();
  const day = (ts) => ts ? new Date(ts - ts.getTimezoneOffset() * 60000).toISOString().slice(0, 16).replace("T", " ") : "?";
  if (TODO === "done") {
    const project = line(FIRST).toLowerCase().replace(/[ _]+/g, "-");      // one name per project, however it was typed
    db.worklog.insertOne({ ts: new Date(), vm, agent: WHO, project, summary: line(REST) });
    print(`Added to the worklog (${project}).`);
  } else if (TODO === "claim") {
    const _id = line(FIRST);
    try {
      db.claims.insertOne({ _id, ts: new Date(), vm, agent: WHO });
      print(`Yours: ${_id}`);
    } catch (error) {
      if (error.code !== 11000) throw error;
      const has = db.claims.findOne({ _id }) ?? {};
      const mine = has.vm === vm && has.agent === WHO;
      print(`Taken: ${_id} belongs to ${has.vm}, ${has.agent}, since ${day(has.ts)}. ${mine ? "If that was you, go on; if it was another session, leave it alone." : "Leave it alone."}`);
      quit(3);
    }
  } else {
    const words = line(`${FIRST} ${REST}`).split(" ").filter(Boolean).map((word) => new RegExp(word.replace(/[^\w\s]/g, "\\$&"), "i"));
    const both = words.map((word) => ({ $or: [{ project: word }, { summary: word }] }));
    // The plain list opens every session (agent-vault start), so it goes without what the jobs report each night or week, and
    // without the mail check, which retells what strangers wrote. A search finds them, but not that there was no new mail.
    const routine = words.length ? { project: "inbox-check", summary: /\b0 (new|recorded)|recorded 0|no new|none new|nothing new/i }
      : { project: { $in: ["inbox-check", "vault-tidy", "vault-cost"] } };
    const found = db.worklog.find({ $nor: [routine], $and: [{}, ...both] }).sort({ ts: -1 }).limit(words.length ? 5 : 10).toArray();
    if (!found.length) print("Nothing about that in the worklog.");
    for (const entry of found) {
      const text = line(entry.summary), most = words.length ? 700 : 300;
      print(`${day(entry.ts)} ${entry.vm} ${entry.agent}, ${line(entry.project) || "no project"}: ${text.length > most ? `${text.slice(0, most)} …` : text}`);
    }
  }'
EOF
chmod 755 "$bin"
}

install_and_try() {
command -v mongosh >/dev/null \
  || die "mongosh is missing in this VM. Run setup-agent-vm.sh in the VM, then repeat --add-vm on the host."
grep -q '^AGENT_DB_URI=mongodb://' "$conf" 2>/dev/null \
  || die "$conf holds no database login. Run 'setup-host-db.sh --add-vm $vm' on the host."
chmod 600 "$conf"
install_command

# One real write, end to end: network path, login and write access. </dev/null because
# this script itself arrives on stdin, which mongosh would otherwise read.
written=$("$bin" --eval "db.worklog.insertOne({ts: new Date(), vm: '$vm', agent: 'setup', summary: 'VM enrolled in the shared database'}).acknowledged" </dev/null 2>&1) || true
[[ $written == true ]] \
  || die "this VM could not write to the shared database. Check on the host: ./setup-host-db.sh --check"
echo "$vm can write to the shared database."
}
if ((rules_only)); then install_command; else install_and_try; fi

# --------------------------------------------------------------------- agent instructions

begin='<!-- agent-vm-setup shared database: begin (managed block; setup-host-db.sh --add-vm rewrites it) -->'
end='<!-- agent-vm-setup shared database: end -->'

# read, not $(cat <<EOF): bash 3.2 (macOS, where the tests may run) trips over the
# apostrophes of a here-document inside $( ). read returns non-zero at the end of input.
read -r -d '' body <<EOF || true
## Shared database

All agents on all agent VMs share one MongoDB database, \`agents\`, on the host: who does
what, and what is done, so that work is neither repeated nor lost. This VM is \`$vm\`.

- **Before you start** what another agent may have touched: \`agent-db log WORDS\` shows the
  last entries on a topic, \`agent-db log\` the last ten.
- **When a piece of work is done:** \`agent-db done PROJECT "WHAT YOU DID"\`, one entry, with
  the project's name as the log already has it.
- **So that only one agent does a thing:** \`agent-db claim NAME\` before you start. If it is
  taken, leave it alone.
- For all else \`agent-db\` is \`mongosh\`, signed in: \`agent-db --eval 'JAVASCRIPT'\`. For JSON
  add \`--json=relaxed\` and end a \`find\` with \`.toArray()\`.
- Other shared data has a collection of its own, one document per item, with \`ts\`, \`vm\` and
  \`agent\` on each. Write atomically: a single \`insertOne\`, \`updateOne\` or
  \`findOneAndUpdate\`, or a transaction (\`session.withTransaction\`) when several documents
  change together. To read first and write afterwards is not atomic.
- No passwords, tokens or other secrets. Do not delete or rewrite other agents' documents.
EOF

# put_block FILE: replace our block in FILE, or append it. The rest of the file is kept,
# and it is written in place, so a symlinked file and its permissions stay as they are.
put_block() {
  local file=$1 tmp
  if [[ -f $file ]] && grep -qF -- "${begin%% (*}" "$file" && ! grep -qxF -- "$end" "$file"; then
    echo "$file was left as it is: the block in it has lost its last line, '$end'. Put it back right below the block's last sentence, then run this again." >&2
    return 0
  fi
  mkdir -p "$(dirname "$file")"
  tmp=$(mktemp)
  if [[ -f $file ]]; then
    # Drop the old block; hold blank lines back so none pile up before the new one.
    # The block is found by the start of its first line, so its wording may change.
    awk -v b="${begin%% (*}" -v e="$end" '
      index($0, b) == 1 { skip = 1; blank = "" }
      skip { if ($0 == e) skip = 0; next }
      /^[[:space:]]*$/ { blank = blank $0 "\n"; next }
      { printf "%s", blank; blank = ""; print }' "$file" >"$tmp"
  fi
  if [[ -s $tmp ]]; then echo >>"$tmp"; fi
  printf '%s\n%s\n%s\n' "$begin" "$body" "$end" >>"$tmp"
  cat "$tmp" >"$file"
  rm -f "$tmp"
}

put_block "$HOME/.claude/CLAUDE.md"    # Claude Code: user instructions
put_block "$HOME/.codex/AGENTS.md"     # Codex: global instructions
put_block "$HOME/.gemini/AGENTS.md"    # Antigravity: global rules

# Earlier versions also gave Hermes this text as a skill. Hermes is no longer part of
# the setup; remove the skill this script wrote, and only that.
rm -rf "$HOME/.hermes/skills/shared-database"

echo "Told Claude Code, Codex and Antigravity about the shared database."
