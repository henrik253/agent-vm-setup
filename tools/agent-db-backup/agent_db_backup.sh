#!/usr/bin/env bash
# agent-db-backup: the shared database in a private GitHub repo, one commit a night, and the way back.
#
#   agent-db-backup            export the database `agents`, commit what changed, push
#   agent-db-backup --restore  load the backup into the shared database this VM is signed in to, when that is still
#                              empty (a new host); or into the one at AGENT_DB_RESTORE_URI (a variable, so that a
#                              login never stands in a command). It takes the newest backup from GitHub; when an
#                              older commit is checked out in the folder, it takes that night.
#
# The backup is ~/agent-db-backup, with the private repo agent-db-backup as its remote; both are made on the
# first run. One VM does it (AGENT_JOBS="db-backup"). It holds no secrets, because the database holds none, but
# it does hold personal data, so nothing is pushed to a repo that is not private.
# The monitor's database is not in here: a VM may not read it, and it is larger and matters less.
# Exit code: 0 = backed up (or restored), 3 = nothing had changed, 1 = failed, and then the worklog says so.
set -euo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
backup=${AGENT_DB_BACKUP_DIR:-$HOME/agent-db-backup}
name=agent-db-backup
export GIT_TERMINAL_PROMPT=0 AGENT_DB_BACKUP_DIR=$backup

if [[ ${1:-} == --restore ]]; then
  uri=${AGENT_DB_RESTORE_URI:-$(sed -n 's/^AGENT_DB_URI=//p' "$HOME/.config/agent-vm/db.env" 2>/dev/null || true)}
  [[ -n $uri ]] || { echo "This VM has no login for the shared database yet (setup-host-db.sh --add-vm), and AGENT_DB_RESTORE_URI is not set." >&2; exit 1; }
  [[ -d $backup/.git ]] || gh repo clone "$name" "$backup" -- --quiet || { echo "The repo $name could not be cloned." >&2; exit 1; }
  if git -C "$backup" symbolic-ref --quiet HEAD >/dev/null; then      # no earlier night is checked out
    git -C "$backup" pull --quiet --ff-only || echo "GitHub did not give the newest backup; what is here is used." >&2
  fi
  [[ -f $backup/agents/_about.json ]] || { echo "There is no backup in $backup." >&2; exit 1; }
  git -C "$backup" log -1 --format="Loading the backup of %cd: %s" --date=short
  AGENT_DB_RESTORE_URI=$uri exec mongosh --nodb --quiet --file "$here/restore.js"
fi
[[ $# == 0 ]] || { sed -n '2,/^set /{/^set /d;s/^# \{0,1\}//;p}' "${BASH_SOURCE[0]}" >&2; exit 1; }

failed() {
  local why=$1
  echo "agent-db-backup: $why" >&2
  WHY=$why agent-db --eval 'db.worklog.insertOne({ts: new Date(), vm: os.hostname(), agent: "agent-db-backup", project: "agent-db-backup",
    summary: "The nightly backup of the shared database FAILED: " + process.env.WHY})' >/dev/null 2>&1 || true
  exit 1
}
in_repo() { git -C "$backup" "$@"; }
visibility() { gh repo view "$owner/$name" --json visibility -q .visibility 2>/dev/null || true; }

owner=$(gh api user -q .login 2>/dev/null) || failed "gh is not signed in, or GitHub cannot be reached"
if [[ -z $(visibility) ]]; then
  gh repo create "$owner/$name" --private --description "Nightly backup of the agents' shared database" >/dev/null 2>&1 \
    || failed "the private repo $name does not exist and this VM may not create it: gh repo create $name --private"
fi
[[ $(visibility) == PRIVATE ]] || failed "the repo $name is not private, so nothing was pushed"
if [[ ! -d $backup/.git ]]; then
  git clone --quiet --depth 1 "$(gh repo view "$owner/$name" --json url -q .url)" "$backup" 2>/dev/null || failed "the repo $name could not be cloned"
fi
[[ $(in_repo remote get-url origin) =~ /$name(\.git)?$ ]] || failed "$backup is not the backup's repo, so nothing in it was touched"
# A run that broke off left files behind; another VM may have made the last backup.
in_repo checkout --quiet -B main 2>/dev/null || true
if in_repo rev-parse --quiet --verify HEAD >/dev/null; then in_repo reset --quiet --hard || failed "$backup could not be cleaned up"; fi
in_repo clean --quiet -fd
if [[ -n $(in_repo ls-remote --heads origin main) ]]; then
  in_repo fetch --quiet --depth 1 origin main && in_repo reset --quiet --hard FETCH_HEAD || failed "the last backup could not be fetched"
fi

said=$(agent-db --file "$here/dump.js" 2>&1 | tail -n 1) || failed "the export stopped: ${said:0:200}"
[[ $said == *documents\ in* ]] || failed "the export stopped: ${said:0:200}"
in_repo add -A 2>/dev/null || failed "git could not store the new state (is the disk full?)"
if in_repo diff --cached --quiet; then echo "Nothing has changed since the last backup."; exit 3; fi
changed=$(in_repo diff --cached --shortstat | sed 's/^ *//; s/ insertions\?(+)/ lines new or changed/; s/, [0-9]* deletions\?(-)//')
in_repo commit --quiet -m "agents, $(date +%F): $said ($changed)" || failed "git could not commit the backup"
in_repo push --quiet origin main || failed "the backup is saved here ($backup), but could not be pushed"
# Keep only the last state on this machine; GitHub has every night.
in_repo fetch --quiet --depth 1 origin main && in_repo reflog expire --expire=now --all && in_repo gc --quiet --prune=now || true
echo "Backed up: $said ($changed)."
