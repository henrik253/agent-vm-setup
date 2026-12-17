#!/usr/bin/env bash
# Runs INSIDE a VM as its normal user. The host's `setup-host-db.sh --add-vm` feeds it
# over SSH. It holds no secrets: the database login is already in
# ~/.config/agent-vm/db.env when it starts.
#
# It installs the `agent-db` command, proves with one real write that this VM can use
# the shared database, and then tells each agent about the database in the file that
# agent reads on every start.
#
# Usage: enroll-vm-db.sh [VM_NAME]      (VM_NAME defaults to the hostname)
set -euo pipefail

vm=${1:-$(hostname)}
conf="$HOME/.config/agent-vm/db.env"
bin="$HOME/.local/bin/agent-db"

die() { echo "ERROR: $*" >&2; exit 1; }

[[ $vm =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "invalid VM name '$vm'"
command -v mongosh >/dev/null \
  || die "mongosh is missing in this VM. Run setup-agent-vm.sh in the VM, then repeat --add-vm on the host."
grep -q '^AGENT_DB_URI=mongodb://' "$conf" 2>/dev/null \
  || die "$conf holds no database login. Run 'setup-host-db.sh --add-vm $vm' on the host."
chmod 600 "$conf"

mkdir -p "$(dirname "$bin")"
cat >"$bin" <<'EOF'
#!/usr/bin/env bash
# mongosh, signed in to the database that all agent VMs share (it runs on the host).
# Written by agent-vm-setup. The login comes from the host: setup-host-db.sh --add-vm
uri=$(sed -n 's/^AGENT_DB_URI=//p' "$HOME/.config/agent-vm/db.env" 2>/dev/null)
if [[ -z $uri ]]; then
  echo "agent-db: this VM has no login for the shared database. On the host, run: ./setup-host-db.sh --add-vm $(hostname)" >&2
  exit 1
fi
exec mongosh "$uri" --quiet "$@"
EOF
chmod 755 "$bin"

# One real write, end to end: network path, login and write access. </dev/null because
# this script itself arrives on stdin, which mongosh would otherwise read.
written=$("$bin" --eval "db.worklog.insertOne({ts: new Date(), vm: '$vm', agent: 'setup', summary: 'VM enrolled in the shared database'}).acknowledged" </dev/null 2>&1) || true
[[ $written == true ]] \
  || die "this VM could not write to the shared database. Check on the host: ./setup-host-db.sh --check"
echo "$vm can write to the shared database."

# --------------------------------------------------------------------- agent instructions

begin='<!-- agent-vm-setup shared database: begin (managed block; setup-host-db.sh --add-vm rewrites it) -->'
end='<!-- agent-vm-setup shared database: end -->'

# read, not $(cat <<EOF): bash 3.2 (macOS, where the tests may run) trips over the
# apostrophes of a here-document inside $( ). read returns non-zero at the end of input.
read -r -d '' body <<EOF || true
## Shared database

Every agent on every agent VM shares one MongoDB database, \`agents\`, which runs on the
host. Use it to find out what other agents have already done and to record what you
did, so that work is neither repeated nor lost. This VM is \`$vm\`.

- \`agent-db\` is \`mongosh\`, already signed in: \`agent-db --eval 'JAVASCRIPT'\`. Add
  \`--json=relaxed\` for JSON output.
- Before you start work that another agent may have touched, read the latest entries:
  \`agent-db --eval 'db.worklog.find().sort({ts: -1}).limit(20)'\`
- When you finish a piece of work, add one entry. \`agent\` is your own name
  (claude-code, codex, antigravity or hermes):
  \`agent-db --eval 'db.worklog.insertOne({ts: new Date(), vm: "$vm", agent: "YOUR NAME", project: "REPO OR TOPIC", summary: "WHAT YOU DID"})'\`
- Keep other shared data in a collection of its own, one document per item, and put
  \`ts\`, \`vm\` and \`agent\` on every document.
- Write atomically. A single \`insertOne\`, \`updateOne\` or \`findOneAndUpdate\` happens
  completely or not at all. Reading first and writing afterwards is not atomic: another
  agent can write in between. To make sure only one agent does a thing, insert a
  document with that thing as \`_id\` before you start. If the insert fails with a
  duplicate key error (E11000), another agent already has it; leave it alone:
  \`agent-db --eval 'db.claims.insertOne({_id: "WHAT YOU CLAIM", ts: new Date(), vm: "$vm", agent: "YOUR NAME"})'\`
- When several documents have to change together, use a transaction
  (\`session.withTransaction\`).
- Never store passwords, tokens or other secrets there. Do not delete or rewrite other
  agents' documents.
EOF

# put_block FILE: replace our block in FILE, or append it. The rest of the file is kept,
# and it is written in place, so a symlinked file and its permissions stay as they are.
put_block() {
  local file=$1 tmp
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

# Hermes has no global instruction file, only its persona (SOUL.md). A skill is its
# documented place for standing know-how: the description is always in its prompt.
mkdir -p "$HOME/.hermes/skills/shared-database"
cat >"$HOME/.hermes/skills/shared-database/SKILL.md" <<EOF
---
name: shared-database
description: MongoDB shared by all agents on all agent VMs. Load it before starting work another agent may have touched, and after finishing work, to read and record what has been done.
version: 1.0.0
---
$body
EOF

echo "Told Claude Code, Codex, Antigravity and Hermes about the shared database."
