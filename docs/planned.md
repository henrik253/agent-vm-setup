# Roadmap

## Public VPS

**Proposed.** Host selected websites on a virtual private server so they stay
available when the home laptop is off. Keep the agent dashboard, VM screens,
vaults and MongoDB private. Live VM access still requires the home host to be online.

### Choose what to host

- [ ] List each website, its audience, domain, runtime, storage and database needs.
- [ ] Identify dependencies on the home network. Move required public site data to
      separate VPS storage or defer that site until it can run independently.
- [ ] Pick a low-risk pilot site. Compare providers by region, resources, backups
      and total monthly cost. Agree on a budget before renting a server.

### Prepare the server

- [ ] Provision a supported Ubuntu LTS release and enable provider account MFA.
- [ ] Create a non-root administrator, verify SSH key access and test the provider's
      recovery console before disabling password and root SSH logins.
- [ ] Limit administration to a private network such as Tailscale. Allow public
      web traffic on TCP ports 80 and 443 only. Check both IPv4 and IPv6.
- [ ] Enable security updates and configure a reverse proxy with automatic HTTPS.
- [ ] Run each site under a separate service account. Keep secrets outside Git
      and bind application and database ports to local interfaces.

### Deploy and verify

- [ ] Deploy the pilot to a staging subdomain. Test sign-in, data persistence,
      HTTPS renewal and service startup after a reboot.
- [ ] Set up encrypted off-server backups and restore them into a test instance.
- [ ] Add uptime, disk usage and backup failure alerts. Confirm an alert arrives.
- [ ] Once the paused updates project resumes, connect tested GitHub Actions
      builds to a separate VPS deployment process. Test rollback to a prior build.
- [ ] Record the previous DNS settings, switch the pilot domain and verify it
      from mobile data with the home laptop offline and the VPN disconnected.
- [ ] Confirm private services remain unreachable from the public internet.
      Document recovery steps and repeat the checklist for each remaining site.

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

Noted 2026-12-16. The monitor (README, "Agent monitor") follows Claude Code and
Codex. It was built on a development machine and tested there against a throwaway
MongoDB with logins turned on.

- **First installation on the real host.** `setup-host-monitor.sh` has not run on Ubuntu
  yet. Its steps with apt, systemd, ufw, `virsh` and Tailscale are untested, and so is
  `scripts/enroll-vm-monitor.sh` inside a real VM. The first run there is the test:
  install, add one VM, then `./setup-host-monitor.sh --check`. From inside a VM,
  `curl http://192.168.122.1:8080` must be refused.
- **Hermes.** Removed from the setup on 2026-12-17; Claude Code and Codex do its work,
  and its browser is now Agent Chrome. The monitor still shows whether Hermes runs. If it
  comes back, it needs an adapter (`monitor/collector/agent_collector/adapters/`). What
  is known so far, mostly from the Hermes source, so check the schema in a VM first:
  - Sessions are in `~/.hermes/state.db` and `~/.hermes/profiles/<name>/state.db`:
    SQLite in WAL mode. Open it read-only (`file:...?mode=ro`) and retry when it is busy.
  - Table `messages` holds the steps (`role`, `content`, `tool_calls`, `tool_call_id`,
    `tool_name`, `timestamp` as seconds since 1970). Table `sessions` holds `id`,
    `model`, `title`, `cwd`, `parent_session_id`, `started_at`, `ended_at`.
  - Every tool call is in `messages`: the assistant row's `tool_calls` holds the name and
    the exact arguments, and a row with `tool_call_id` and `tool_name` holds the result.
    So a write to the shared database through `agent-db` shows up with its full command.
  - Hermes stores no token count per request, only running totals: per session in
    `sessions` (`input_tokens`, `output_tokens`, `cache_read_tokens`,
    `cache_write_tokens`, `reasoning_tokens`), and per session and model in
    `session_model_usage` (the same, plus `api_call_count`, `billing_provider` and
    `estimated_cost_usd`). Use the latter: with a fallback provider one session uses
    several models. `messages.token_count` exists; whether it is filled is unknown. The
    adapter has to report the increase since its last look and keep the last totals in
    the collector's own state file. It cannot ask the database for them: a VM's login
    may add to `agents_monitor` and not read it.
  - Checked against the Hermes v1.0.6 source (`persistence/sqlite/_schema_ddl.py`), not
    yet against a `state.db` Hermes has written.
- **Antigravity.** Left out on purpose. Its steps are readable
  (`~/.gemini/antigravity/brain/<conversation>/.system_generated/logs/transcript.jsonl`),
  but its token counts exist only in undocumented files and behind a private local API
  that other software may not use. The overview shows whether it runs.
- **Later, if wanted:** stopping or messaging an agent from the dashboard,
  notifications, and an exact "waiting for approval" status taken from the agents'
  hooks instead of the estimate.
