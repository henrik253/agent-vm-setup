# agent-vm-setup

This repo turns Ubuntu 26.04 Desktop VMs into workstations for AI agents. A host laptop
runs the VMs and a MongoDB that they share. `README.md` is the guide for the person who
owns the machines. This file is for you.

## Files

| File | Runs on | What it does |
|---|---|---|
| `bootstrap.sh` | VM | First command on a fresh VM: installs git and Claude Code, signs in, starts you |
| `setup-agent-vm.sh` | VM | Installs everything else. Also `--check`, `--db-client`, `--reset-identity` |
| `setup-agent-auth.sh`, `scripts/setup_agent_auth.py` | VM | Install the subscription credentials that the host sends over |
| `setup-host-db.sh` | host | The shared MongoDB, and one database login per VM |
| `scripts/enroll-vm-db.sh` | VM | Sent over SSH by `setup-host-db.sh --add-vm` |
| `setup-host-firewall.sh` | host | Turns on ufw: what the VMs and the home network may reach on the host |
| `scripts/enroll-vm-vault.sh` | VM | Sent over SSH from the host: the VM's own memory, an Obsidian vault in a private GitHub repo |
| `setup-host-monitor.sh` | host | The agent monitor: its server, database login, firewall rules, Tailscale |
| `scripts/enroll-vm-monitor.sh` | VM | Sent over SSH by `setup-host-monitor.sh --add-vm`; installs the collector |
| `monitor/collector/` | VM | Python: reads the agents' session logs, reports to the database `agents_monitor` |
| `monitor/server/` | host | Python (FastAPI): the dashboard's API, sign-in, live stream, VM screens |
| `monitor/web/` | host | React and TypeScript: the dashboard, built to `monitor/web/dist/` |
| `tools/agent-vault/` | VM | The memory tool for `~/vault`; one Python file per tool topic, standard library only |
| `tools/agent-db-backup/` | VM | The shared database in a private GitHub repo, every night, on the one VM whose `AGENT_JOBS` name `db-backup` |
| `tools/registry.json`, `tools/agent-mail/` | VM | The agents' extra tools; `setup-agent-vm.sh` installs exactly these |
| `jobs/registry.json` | VM | Scheduled agent runs, chosen per VM with `AGENT_JOBS` |
| `tests/` | anywhere | Unit tests, with fake CLIs |
| `docs/architecture.md` | | One-page overview: parts, technologies, where the dashboard's data comes from |
| `docs/planned.md` | | Things that are decided but not built yet |

## Installing an agent VM

This section applies when `bootstrap.sh` started you. You are then inside a fresh VM, in
a checkout of this repo, and the person is sitting at the terminal. `bootstrap.sh` has
installed git and Claude Code. Until it ends, it has given this user sudo without a
password, so `sudo` works in your commands.

Your job is to finish the installation, and to leave the scripts better than you found
them: whatever goes wrong on this VM should not go wrong on the next one. That is why a
failure is repaired in the script and committed, not worked around by hand.

1. **Run the setup command** from your first message (`./setup-agent-vm.sh --yes`,
   possibly with variables in front). It takes 10 to 30 minutes, so start it in the
   background and follow `~/setup-agent-vm.log`. Every step starts with a `==> ` line.
2. **Judge the result.** The run is good when the log ends with the "Next:" notes and
   `./setup-agent-vm.sh --check` shows no `NOT FOUND`, every service as running or
   active, and nothing marked `EXPOSED`. Some lines are expected at this point and
   are fine: Chrome CDP "not running", `agent-db` "not installed yet", the mail
   account "none yet", jobs "none in this VM", the shared database "no login yet",
   and the monitor's collector "not installed".
3. **When a step fails, repair it** as described below, then run the setup command
   again from the top. It skips or refreshes what is already done.
4. **Leave the person's and the host's parts alone.** Do not sign in to Codex,
   Antigravity, Chrome, Tailscale or GitHub, and do not install credentials or
   the database login: the host sends those later. Do not touch
   `/etc/sudoers.d/agent-vm-bootstrap`; `bootstrap.sh` removes it.
5. **Report**, briefly: what the check shows, what failed and how you repaired it, the
   commits you made and whether they are pushed, and anything that is still broken.
   Then ask the person to leave with `/exit`, so that `bootstrap.sh` can finish.

### Repairing a failed step

- Find the cause before changing anything. Read the log around the failure and run the
  failing command on its own.
- If the cause is temporary (no network, a mirror that is down, a rate limit), run the
  setup again. Do not change the script for it.
- Otherwise change the script so that the step works here and still works where it
  worked before. A fix that only fits this VM helps nobody after it.
- Do not buy a passing run by dropping a safeguard. Signature checks stay on (no
  `trusted=yes`, no `--allow-unauthenticated`, no `curl -k`). No firewall port is
  opened. Chrome's debugging port stays on `127.0.0.1`. Credential files stay private.
  These protect a machine on which agents work with the person's accounts.
- If something from a third party is gone or broken and there is no sound fix, make
  that step `warn` and carry on, as `setup_antigravity` does. The rest then installs,
  and the gap is listed under "Warnings". Say so in your report.
- Run the checks below before you commit.
- Make one commit per repair. The message says what failed (the step, the error, the
  Ubuntu version and architecture) and why the change fixes it. If the repair changes
  what a person has to do, update `README.md` in the same commit.
- If `git config user.name` or `user.email` is empty, ask the person for them. Never
  invent an identity.
- Push with `git push` if `gh auth status` succeeds. On a fresh VM it usually does not
  yet. Then leave the commits where they are and say so in your report; the person
  pushes them after gh has been signed in.
- Never commit secrets or values that belong to one machine: tokens, `.env` files,
  `auth.json`, this VM's hostname or addresses.

## Changing the scripts

- Every step is re-runnable: it checks before it acts, so a second run only fills gaps.
- The scripts run as the normal user and call `sudo` themselves. Ubuntu 26.04's sudo is
  sudo-rs: it ignores `sudo -E` (pass variables through `sudo env NAME=value ...`), and
  `sudo -v` wants a terminal even when no password is needed.
- Each shell script works on its own, without sourcing another file. That
  `setup-agent-vm.sh` and `setup-host-db.sh` repeat a few helpers is deliberate.
- Secrets never appear in command arguments, in output or in the log. They travel
  through stdin, the environment or files with mode `0600`.
- A third-party apt repo that has no suite for this Ubuntu release yet falls back to
  `noble` through `pick_suite`, which also records the fallback for the final notes.
- `README.md` is the installation guide. Keep it in step with what the scripts do.
- A new tool for the agents goes into `tools/registry.json` first, and is installed with
  `register_tool`. A new scheduled job goes into `jobs/registry.json`. The tests check
  that nothing is installed beside them.

Checks:

```bash
bash -n bootstrap.sh setup-agent-vm.sh setup-agent-auth.sh setup-host-db.sh scripts/enroll-vm-db.sh \
        setup-host-monitor.sh scripts/enroll-vm-monitor.sh setup-host-firewall.sh scripts/enroll-vm-vault.sh
python3 -m unittest discover -s tests
```

After a change in `monitor/server/` or `monitor/web/`, also run:

```bash
(cd monitor/server && uv sync --locked) && monitor/server/.venv/bin/python -m unittest tests.test_monitor_server
(cd monitor/web && npm ci && npm run build)
```

The plain `python3` run skips the server tests that need its packages.

The tests cover the credential installer, the VM side of the database enrollment, and
the agent monitor: its collector, its server, the VM side of its enrollment, and the
settings and database steps of `setup-host-monitor.sh`. The rest of the provisioning
scripts has none: test a change to them by running it on a real
Ubuntu 26.04 system, and say plainly what you could not test.
