# Planned

Things that are already decided or prepared outside this repo, but that the setup does
not build yet.

## Agent mailbox

Noted 2026-12-16.

- **What exists:** an email address under Henrik's name, created for the agents to use.
  The address itself is deliberately not written here, because this repo is pushed to
  GitHub.
- **What it is for:** the agents watch it. When something important arrives, for
  example a job acceptance, they notify Henrik and log it for him.
- **Not built yet:** nothing in this repo gives the agents access to the mailbox.

Open points for when this is built:

- How the agents get access to the mailbox, and how that login reaches each VM. "Connect
  a VM" in the README does this for the subscription credentials.
- Which agent on which VM watches it, and how often.
- How Henrik is notified.
- Where it is logged. The shared database (README, "Shared database") is the obvious place: one
  document per message, claimed by its `_id` so that only one agent handles it.

## Agent monitor: what is left

Noted 2026-12-16. The monitor (README, "Host 8 — Agent monitor") follows Claude Code and
Codex. It was built on a development machine and tested there against a throwaway
MongoDB with logins turned on.

- **First installation on the real host.** `setup-host-monitor.sh` has not run on Ubuntu
  yet. Its steps with apt, systemd, ufw, `virsh` and Tailscale are untested, and so is
  `scripts/enroll-vm-monitor.sh` inside a real VM. The first run there is the test:
  install, add one VM, then `./setup-host-monitor.sh --check`. From inside a VM,
  `curl http://192.168.122.1:8080` must be refused.
- **Hermes.** There is no adapter yet (`monitor/collector/agent_collector/adapters/`).
  Known from the Hermes source, not from a real installation, so check the schema in a
  VM first:
  - Sessions are in `~/.hermes/state.db` and `~/.hermes/profiles/<name>/state.db`:
    SQLite in WAL mode. Open it read-only (`file:...?mode=ro`) and retry when it is busy.
  - Table `messages` holds the steps (`role`, `content`, `tool_calls`, `tool_call_id`,
    `tool_name`, `timestamp` as seconds since 1970). Table `sessions` holds `id`,
    `model`, `title`, `cwd`, `parent_session_id`, `started_at`, `ended_at`.
  - Hermes stores no token count per request, only running totals per session. The
    adapter has to report the increase since its last look and keep the last totals in
    the collector's own state file. It cannot ask the database for them: a VM's login
    may add to `agents_monitor` and not read it.
- **Antigravity.** Left out on purpose. Its steps are readable
  (`~/.gemini/antigravity/brain/<conversation>/.system_generated/logs/transcript.jsonl`),
  but its token counts exist only in undocumented files and behind a private local API
  that other software may not use. The overview shows whether it runs.
- **Later, if wanted:** stopping or messaging an agent from the dashboard,
  notifications, and an exact "waiting for approval" status taken from the agents'
  hooks instead of the estimate.
