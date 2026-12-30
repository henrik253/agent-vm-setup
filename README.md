# agent-vm-setup

Scripts that turn fresh **Ubuntu 26.04 Desktop** VMs into workstations for AI agents
(Claude Code, Codex, Antigravity). An **Ubuntu 26.04 laptop** hosts the VMs, the
database the agents share, and a dashboard that shows what they do.

- [Architecture](#architecture)
- [Install: host machine](#install-host-machine)
- [Install: agent machine](#install-agent-machine)
- [Connect a VM](#connect-a-vm)
- [Run](#run)

## Architecture

A one-page overview, with the technologies and where the dashboard's data comes from:
[docs/architecture.md](docs/architecture.md).

```mermaid
flowchart TB
  you["You: browser in your network or over Tailscale"]
  subgraph host["Host machine: laptop, Ubuntu 26.04, libvirt"]
    monitor["Agent monitor, port 8080<br/>FastAPI server and React dashboard"]
    db[("MongoDB, port 27017<br/>agents: shared memory<br/>agents_monitor: sessions, token use")]
    monitor -- reads --> db
  end
  subgraph vm["Agent machine: one per VM, Ubuntu 26.04 Desktop"]
    agents["Claude Code, Codex, Antigravity"]
    chrome["Agent Chrome<br/>debugging port on 127.0.0.1:9222"]
    collector["Collector<br/>reads the agents' session logs"]
    agents -- "browser tool: chrome-devtools" --> chrome
    jobs["Scheduled jobs<br/>systemd timers"]
    jobs -- "claude -p" --> agents
  end
  gmail[("Agents' mailbox")]
  jobs -- "mail tool: agent-mail, read-only" --> gmail
  you -- password --> monitor
  agents -- "agent-db: read and write" --> db
  collector -- "add only" --> db
  host -. "SSH: credentials, logins, collector" .-> vm
  monitor -. "virsh: screenshots" .-> vm
```

| Part | Where | What it is |
|---|---|---|
| Agents | VM | Claude Code, Codex CLI, Antigravity. Also Chrome, Node.js (nvm), Python (uv), git, gh, ripgrep, fd, jq, tmux |
| Shared database | host | One MongoDB 9.0. Every VM has its own login to the database `agents`. The agents keep a work log there and claim tasks, so no two do the same thing |
| Agent monitor (optional) | host | A dashboard: sessions, every step live, conversations, token use, the VMs' screens, the work log |
| Collector (optional) | VM | Reports the session logs of Claude Code and Codex to the database `agents_monitor` |
| Tools and jobs | VM | The agents' extra tools (`tools/registry.json`) and their scheduled runs (`jobs/registry.json`). The monitor lists both |

What limits access:

- **VM:** `ufw` allows SSH in and nothing else. Chrome's debugging port listens on
  `127.0.0.1` only.
- **Database:** listens on `127.0.0.1` and on the VM bridge (`192.168.122.1`), not in
  your network. Nothing can be read or written without a login.
- **Monitor:** one password. Requests from the VMs' network are refused, so the agents
  cannot open it. A VM's login may add to `agents_monitor`, not read it.
- **Secrets:** stored in files with mode `0600`. They are never printed and never passed
  as command arguments.

| Script | Runs on | What it does |
|---|---|---|
| `bootstrap.sh` | VM | First command on a fresh VM. Installs git and Claude Code, which then runs the rest |
| `setup-agent-vm.sh` | VM | Installs everything in the VM. `--check` shows its state |
| `setup-agent-auth.sh` | VM | Installs the subscription credentials that the host sends |
| `setup-host-db.sh` | host | The shared database. `--add-vm` gives a VM its login |
| `setup-host-monitor.sh` | host | The agent monitor. `--add-vm` installs the collector in a VM |
| `setup-host-firewall.sh` | host | Turns on the firewall: the VMs reach only DNS, DHCP and the database on the host, and no private network |

Every script can be run again: it only fills in what is missing.

## Install: host machine

Everything here runs on the laptop, not in a VM. It assumes Ubuntu 26.04 with GNOME and
VMs managed by libvirt (virt-manager, `virsh`) on its default network `virbr0`. VMs made
in GNOME Boxes do not work with this setup: move them to the libvirt `default` network.

### 1. Keep the laptop awake

The VMs only run while the laptop does. Keep it on mains power and turn off suspend:

```bash
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type 'nothing'

sudo mkdir -p /etc/systemd/logind.conf.d
sudo tee /etc/systemd/logind.conf.d/no-lid-sleep.conf >/dev/null <<'EOF'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
EOF
sudo systemctl restart systemd-logind
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

Start the VMs with the laptop:

```bash
virsh autostart agent-vm1
virsh autostart agent-vm2
```

### 2. Reach the VMs over SSH

Give each VM a fixed address (`virsh domiflist agent-vm1` shows its MAC):

```bash
virsh net-update default add ip-dhcp-host \
  "<host mac='52:54:00:xx:xx:xx' name='agent-vm1' ip='192.168.122.11'/>" --live --config
```

Add an alias per VM. Replace `henrik` with the VM's user:

```bash
cat >> ~/.ssh/config <<'EOF'
Host agent-vm1
  HostName 192.168.122.11
  User henrik
Host agent-vm2
  HostName 192.168.122.12
  User henrik
EOF
```

`ssh agent-vm1` works once the VM is installed, which also installs its SSH server.

### 3. Get this repo

```bash
sudo apt install -y openssh-client git
git clone https://github.com/henrik253/agent-vm-setup.git ~/agent-vm-setup
```

### 4. Shared database

```bash
cd ~/agent-vm-setup && ./setup-host-db.sh
```

This installs MongoDB 9.0 and starts it at boot. The processor needs AVX (Intel Haswell,
AMD Bulldozer or later). The `admin` password is generated and stored in
`~/.config/agent-vm/host-db-admin.env`. Keep that file; it is the only copy.

| Variable | Default | Meaning |
|---|---|---|
| `DB_BRIDGE` | `virbr0` | Host interface on which the VMs reach the host |
| `DB_CACHE_GB` | `0.5` | MongoDB's memory cache. The VMs need the rest of the RAM |

### 5. Agent monitor (optional)

```bash
cd ~/agent-vm-setup && ./setup-host-monitor.sh
```

The script asks for a password for the dashboard (at least 10 characters) and prints the
dashboard's addresses at the end. It needs the shared database from step 4. The server
runs from this checkout, so do not move or delete it.

| Variable | Default | Meaning |
|---|---|---|
| `MONITOR_PORT` | `8080` | Port of the dashboard |
| `MONITOR_BIND` | `0.0.0.0` | `127.0.0.1` makes it reachable over Tailscale only |
| `MONITOR_RETENTION_DAYS` | `30` | How long the agents' steps are kept |
| `MONITOR_VM_DOMAINS` | empty | Only if a VM's libvirt name differs from its VM name: `agent-vm1=ubuntu26.04` |
| `INSTALL_TAILSCALE` | `0` | `1` installs Tailscale if it is missing |

### 6. Firewall

```bash
cd ~/agent-vm-setup && ./setup-host-firewall.sh
```

Ubuntu's firewall (`ufw`) is off until this runs, and every port of the laptop is then
open to the VMs. Afterwards the VMs reach DNS, DHCP and the database on the host and
the internet, but nothing else on the laptop and no private address, so not your home
network. Devices in your network reach the dashboard and SSH.

| Variable | Default | Meaning |
|---|---|---|
| `LAN_ALLOW` | `22/tcp` | Other ports your network may reach, for example `"22/tcp 1978:1979/tcp 1978/udp"` |
| `VM_LAN_ACCESS` | `0` | `1` lets the VMs reach private addresses again |

## Install: agent machine

Everything here runs inside a VM: a fresh Ubuntu 26.04 Desktop, a normal user with
`sudo`, network access. **Take a VM snapshot first.**

### 1. Bootstrap

In the VM's terminal, as your normal user:

```bash
wget https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/bootstrap.sh
NEW_HOSTNAME=agent-vm1 bash bootstrap.sh
```

`bootstrap.sh` asks for your password once and then:

1. Installs `git` and `curl` and clones this repo to `~/agent-vm-setup`.
2. Installs Claude Code and signs it in with your Claude subscription. A browser opens
   for that. If none does, open the link it shows on any device and paste the code back.
3. Starts Claude Code, which installs everything else with `setup-agent-vm.sh`. This
   takes 10 to 30 minutes.

While it runs, your user has `sudo` without a password, because Claude Code cannot type
one. `bootstrap.sh` removes that rule when it ends.

What you do:

- If Claude Code waits with an empty prompt after its first-start questions, type
  `install this VM`.
- If it asks for a git name and email, give them. It needs them to commit.
- When it reports that it is done, type `/exit`. `bootstrap.sh` then prints the VM's state.
- Log out and in again, so new terminals find the installed tools.

| Variable | Default | Meaning |
|---|---|---|
| `NEW_HOSTNAME` | unchanged | The VM's hostname |
| `INSTALL_TAILSCALE` | `0` | `1` installs Tailscale. Run `sudo tailscale up --ssh` afterwards |
| `SWAP_GB` | `6` | Size of the swap file, if the VM has less than 4 GB of swap |
| `CLAUDE_PERMISSION_MODE` | `auto` | `auto`: a built-in safety check judges each action. `manual`: Claude Code asks you before every command |

**When a step fails,** Claude Code repairs the script itself and commits the repair, so
the next VM does not hit the same problem ([`CLAUDE.md`](CLAUDE.md) has its
instructions). The next VM only gets repairs that are on GitHub. Review and push them
once `gh` is signed in on this VM:

```bash
cd ~/agent-vm-setup && git log -p @{upstream}.. && git push
```

**Without Claude Code,** run the setup yourself:

```bash
sudo apt update && sudo apt install -y git curl
git clone https://github.com/henrik253/agent-vm-setup.git ~/agent-vm-setup
cd ~/agent-vm-setup && NEW_HOSTNAME=agent-vm1 ./setup-agent-vm.sh
```

### 2. Connect it from the host

Go to [Connect a VM](#connect-a-vm), then come back for step 3.

### 3. Remaining sign-ins

| Tool | How |
|---|---|
| Git | `git config --global user.name "Your Name"` and `git config --global user.email "you@example.com"` |
| GitHub | Done if the credentials carried a `GH_TOKEN`. Otherwise `gh auth login`, then `gh auth setup-git` |
| Antigravity | Open it from the app menu and sign in with Google |
| Chrome | Start "Agent Chrome" from the app menu and sign in to the sites the agents should use. Leave it open: Claude Code and Codex control this window |
| Tailscale | `sudo tailscale up --ssh` |

Use dedicated accounts where you do not want the agents to act as you. Then **take the
post-setup snapshot.**

### An existing VM

- **Set up with an earlier version of this repo:** take a snapshot, then run
  `cd ~/agent-vm-setup && git pull && ./setup-agent-vm.sh` over SSH or from the GNOME
  desktop, and reboot. The run removes the Docker, XFCE, xrdp and Hermes Agent that
  earlier versions installed, and only those. Hermes' data stays in `~/.hermes`, and
  "Hermes Chrome" becomes "Agent Chrome" with its sign-ins. Close Hermes Chrome before
  the run. Anything it puts off is listed under "Warnings".
- **Only the database client:** `./setup-agent-vm.sh --db-client` installs `mongosh` and
  changes nothing else.
- **A clone of another VM:** boot it, run
  `./setup-agent-vm.sh --reset-identity agent-vm2 && sudo reboot`, and connect it from
  the host under its new name. Clone before signing in to anything.

## Connect a VM

Once per VM, after it is installed. Everything here is typed on the host, in
`~/agent-vm-setup`.

### 1. SSH key

```bash
ssh-copy-id agent-vm1
ssh agent-vm1 true       # should not ask for a password now
```

### 2. Subscription credentials

This signs Claude Code and Codex in with your Claude and ChatGPT subscriptions, and
optionally `gh` with a GitHub token. The machine on which you build the file needs a
browser, Claude Code and the Codex CLI.

```bash
claude setup-token                 # prints a token; the same one works for all VMs
mkdir -p "$HOME/.codex-agent-vm1"  # one Codex login per VM, never shared
CODEX_HOME="$HOME/.codex-agent-vm1" codex -c 'cli_auth_credentials_store="file"' login
```

For `gh`, create a classic token at <https://github.com/settings/tokens> with the scopes
`repo`, `read:org` and `gist`.

For the mail tool, sign in to the agents' Google account, turn on 2-Step Verification,
and create an app password (Google Account → Security → App passwords). The VMs sign in
with it alone, so nobody has to confirm a login later. After the file is built, add two
lines to it: `AGENT_MAIL_ADDRESS=` the address, and `AGENT_MAIL_APP_PASSWORD=` the app
password, with or without Google's spaces.

Build the transfer file. It asks for the tokens with hidden input:

```bash
python3 - <<'PY'
import base64, getpass, os
from pathlib import Path

token = getpass.getpass("Claude subscription token: ").strip()
github = getpass.getpass("GitHub token for gh (Enter to skip): ").strip()
auth = Path.home() / ".codex-agent-vm1" / "auth.json"
lines = [f"CLAUDE_CODE_OAUTH_TOKEN={token}",
         f"CODEX_AUTH_JSON_B64={base64.b64encode(auth.read_bytes()).decode('ascii')}"]
if github:
    lines.append(f"GH_TOKEN={github}")
fd = os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as stream:
    stream.write("\n".join(lines) + "\n")
print("Created private .env")
PY
```

Send it to the VM and install it:

```bash
ssh agent-vm1 'umask 077; mkdir -p ~/.config/agent-vm; cat > ~/.config/agent-vm/credentials.env' < .env
ssh agent-vm1 'cd ~/agent-vm-setup && ./setup-agent-auth.sh ~/.config/agent-vm/credentials.env'
```

Delete `.env` afterwards and never commit it. For the next VM, repeat the Codex login
with `.codex-agent-vm2` and change the `auth` path in the snippet.

To renew later, build a new file and run in the VM:
`./setup-agent-auth.sh --replace-codex-auth /path/to/new.env`. Claude's token lasts one
year.

### 3. Database login

```bash
./setup-host-db.sh --add-vm agent-vm1
```

This creates the VM's login, installs the `agent-db` command in the VM, and tells each
agent about the database in the instruction file it reads on every start. Run it again
to renew the password.

### 4. Monitor (optional)

```bash
./setup-host-monitor.sh --add-vm agent-vm1
```

This installs the collector in the VM. It needs the database login from step 3.

### 5. Memory (optional)

```bash
ssh agent-vm1 bash -s -- agent-vm1 < scripts/enroll-vm-vault.sh
```

This gives the agents of the VM a memory of their own: `~/vault`, an Obsidian vault (a
folder of Markdown notes) in a git repo, with the private GitHub repo `agent-vm1-vault`
as its remote, and tells each agent to read and keep it. It needs `gh` signed in and a
git name and email in the VM. The shared database stays the place where the VMs
coordinate. On a VM that was installed anew, the same command fetches the vault back, and
with it Claude Code's own memory, which the nightly care copies into the vault's repo.
The VM's GitHub token must reach that repo: for a fine-grained token, add the repo
under "Only select repositories" with "Contents: Read and write". If the token may not
create repos, create it on the host first: `gh repo create agent-vm1-vault --private`.

What is kept where:

| | What it holds | Who reads it |
|---|---|---|
| `~/vault` | What this VM's agents learned: one topic per note, in `how-to/`, `sites/`, `projects/`, `decisions/`, `notes/`, and opinions in `thoughts/` | the agents of this VM |
| `~/shared-vault`, a second repo you can add | What is true on every VM | all agents |
| The shared database | Who does what, what is done | all agents |
| `~/.local/state/agent-vault/said` | What you and the agents wrote in the chats, since Claude Code deletes its own files after 30 days. Only on this VM, without lines that seem to give a password | `agent-vault said` |

**The tool** `agent-vault` (`setup-agent-vm.sh` installs it) works on both vaults: search,
read, edit, write, move, index, log, archive, check. In the shell the same is
`agent-vault help`. A search takes everyday words, shows the best passage of each note,
and names the words that stand in no note. Of a note over 8 KB, reading shows the top and,
by line, what the rest is about, so that an agent takes the part it needs. Every note has a
header with a summary, the words that should find it (`ask`), tags and a date. An agent
changes a sentence instead of writing a note again; when it does replace a note, the tool
names the sentences and facts that no note holds any more. A long note is split by moving
its sections word for word. Every change is a commit of that note only, joined with what
others pushed. Sessions that save at the same time wait for each other. Text that somebody
had not committed, for example you in Obsidian, gets a commit of its own before an agent's
change, so that it is not taken for the agent's. Nothing is deleted: what is no longer true
goes to `archive/`.

**When a session starts**, and when a long chat was summarized, Claude Code shows the agent
`agent-vault start`: whether you wrote something into the notes, whether GitHub lacks
commits of this VM, what the nightly care could not settle, the last work on all VMs, and
the notes that changed last. It also brings both vaults up to date. It is a hook in `~/.claude/settings.json`, stays silent in
scheduled jobs and waits at most 8 seconds for the network. The other agents run it
themselves.

Two files of a vault say what its agents leave alone: `.closed-topics` (one word per line:
a topic you have closed; never listed, shown or changed, in either vault) and `.keep-as-is`
(one note path per line: read, never changed).

**The nightly care.** Every VM runs the job `vault-tidy` at 03:20, without anything to
choose. A program looks for work first, without using your subscription. An agent starts
for two things only, and costs about 0.7 dollars at list price then:

- **What is no longer true.** The program collects what was done on this VM since the last
  time (the worklog and the closed tasks of the shared database) and lines that have run
  out by themselves: "waits for H7" when H7 is closed, "planned for January 9" on January
  10, "not merged yet". The agent looks for the sentences that still say the old state and
  corrects those the log proves, a few words each. What it cannot prove it leaves and names.
  It starts at once for a line that has run out, else for ten new entries, or for one that
  has waited three days.
- **Notes that are too long for how they are used:** over 8 KB, and read whole so often
  that a split pays within four weeks. The agent moves sections word for word.

While it is there, it repairs links and headers. What it reads can come from outside, so it
has five tools of `agent-vault` and no shell: it cannot rewrite or archive a note, and the
tools refuse a line of its own, a change to a quote or a block of code, and a `command` or
web address that no note has. Then the program counts the words that are gone from the notes
and those that are new. If they are more than corrections take, it takes the night's changes
back. A night that was broken off is checked by the next one, and after two bad nights no
agent starts for a week.

The worklog gets one entry with the result, and `agent-vault tidy --last` shows every change
and what the night could not settle. The start page of a session says when something waits
there, and when the nights stand still. `agent-vault tidy` alone shows what would be done
now. The first VM that finds work in the shared vault in a week claims it and looks after
it.

Each night, with or without an agent, the program also brings both vaults up to date with
GitHub, adds what was said to this VM's record and copies Claude Code's own memory
(`~/.claude/projects/*/memory`) to `assets/claude-memory.json.gz` in the vault, without
files that seem to hold a password or key.

**What it costs.** `agent-vault cost` shows what looking things up cost in the last 7 days
(`--days 30` for longer) and how much of that was wasted: searches that found nothing or
missed, notes read twice, long notes read whole. It reads the VM's Claude Code transcripts
and prints numbers and note names only. Once a week the nightly care writes the sum into the
worklog: `agent-db log vault-cost`.

To install or update only this part in a VM: `./setup-agent-vm.sh --memory` (no sudo).

## Automatic updates

See [Tested releases](docs/updates.md) for GitHub Actions, agent readiness and rollback.

## Run

### The agents

In a VM, in a terminal or over `ssh agent-vm1`:

| Agent | Start |
|---|---|
| Claude Code | `claude` |
| Codex | `codex` |
| Antigravity | From the app menu |

**From anywhere: remote control.** Claude Code and Codex also wait in the background
from the VM's start on, as services that come back after a crash or a restart. Open
claude.ai/code or the Code tab of the Claude app, or the Codex app, and pick the VM
(`agent-vm1-…`). The sessions run in the VM, in `~/workspace`. Claude Code needs two
things once per VM for this:

1. Its own sign-in: `claude auth login` in the VM (bootstrap.sh does this). The
   credential step then leaves the long-lived token out, since it would win over it.
2. Your yes, at a terminal in the VM: `cd ~/workspace && claude remote-control`,
   answer `y`, stop it with Ctrl-C, and run `./setup-agent-vm.sh` again.

`./setup-agent-vm.sh --check` shows both services under "Remote control". Lock your
phone: whoever holds it controls the agents.

**The browser.** Claude Code and Codex have a browser tool, `chrome-devtools`
([Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp)). It
controls "Agent Chrome": start that from the app menu, or with `agent-chrome`, before
you give an agent work on websites. The agent then uses the sites you are signed in to
there, as you. The tool reaches the browser only inside the VM, on `127.0.0.1:9222`. It
sends Google no usage statistics and no visited addresses. Its version is pinned in
`setup-agent-vm.sh` (`CHROME_MCP_VERSION`).

**The mailbox.** The tool `agent-mail` reads the agents' mailbox: `list_messages`
(Gmail search, for example `newer_than:2d`) and `read_message`. It cannot send, delete
or mark mail. Only the scheduled job `inbox-check` gets it, in one VM, so exactly one
reader handles the mail. No Claude Code or Codex session has it: they find what the job
recorded in the shared database (`mail`, `job_applications`). It works once the
credentials carried the mail account.

**The memory.** The tool `agent-vault` reads and writes the VM's own notes in `~/vault` and
the shared ones in `~/shared-vault`, and nothing outside them ("Connect a VM", step 5). It
refuses text shaped like a password or token, and commits and pushes every change.

**Tools and jobs.** Every extra tool is listed in `tools/registry.json`, and
`setup-agent-vm.sh` installs exactly those. A scheduled job is listed in
`jobs/registry.json`. A job with `"everywhere": true` is a workflow all agents share
(`vault-tidy`) and runs on every VM; any other job is domain work and runs in the VMs
that choose it:

```bash
AGENT_JOBS="inbox-check" ./setup-agent-vm.sh     # this VM runs the job from now on
AGENT_JOBS="inbox-check db-backup" ./setup-agent-vm.sh    # and this one too
AGENT_JOBS="" ./setup-agent-vm.sh                # this VM runs only the jobs every VM runs
```

`AGENT_JOBS` names all jobs the VM has chosen: one that is missing there is removed.

A run is `claude -p` in `~/agent-jobs/NAME`, with only the job's tools. Nobody is there
to approve anything, so everything else is refused; `calls` limits a tool to some of its
functions, `max_units` a run to a cost in dollars at list price. A job can name a program
that looks for work first (`first`): when it finds none, no agent starts. A job without a
prompt is that program alone (`db-backup`). A program named in `after` checks what the
agent did. `inbox-check` reads the mail of the
last two days every 30 minutes, records replies to applications in the collections
`mail` and `job_applications`, and marks those that need you (`needs_person: true`).
Run it in one VM only.

### Shared database

In a VM, `agent-db` is `mongosh`, signed in to the database `agents`:

```bash
agent-db log                                     # what was done last, on all VMs
agent-db log contact form                        # the entries with these words
agent-db done website "Fixed the contact form"   # one entry
agent-db claim website:contact-form              # only one agent gets it; ends with 3 when somebody has it
agent-db --eval 'db.worklog.countDocuments()'    # anything else mongosh can do
```

Writes are atomic. A claim is a document with that thing as `_id`: MongoDB accepts exactly
one such insert and refuses every other with the error `E11000`. The same works in every
collection:

```bash
agent-db --eval 'db.job_applications.insertOne({_id: "https://example.com/jobs/123", status: "applying", ts: new Date(), vm: "agent-vm1", agent: "claude-code"})'
agent-db --eval 'db.job_applications.updateOne({_id: "https://example.com/jobs/123"}, {$set: {status: "applied", applied_at: new Date()}})'
```

On the host, as admin:

```bash
./setup-host-db.sh --shell
./setup-host-db.sh --shell --eval 'db.job_applications.find({status: "applied"})'
```

**Backup.** One VM, the one that chooses the job `db-backup` ("Tools and jobs" above; beside
the jobs it has already), writes the database every night into the private GitHub repo
`agent-db-backup`, which it creates itself: one file per collection, one document per
line, one commit a night, so every night of the past can be read again. No agent and no
usage is needed for it. A night that fails leaves an entry in the worklog. The repo holds
what the database holds, so keep it private.

To bring it back, on a new host whose database is still empty: connect a VM ("Connect a
VM", step 3), then run in that VM, before the other VMs are connected:

```bash
agent-db-backup --restore
```

It takes the newest backup from GitHub, loads every collection with its indexes, and stops
without a change when the database holds something already, such as the first entry of a
job. MongoDB wants 500 MB of free disk for it. For an earlier night, check out its commit
first:

```bash
gh repo clone agent-db-backup ~/agent-db-backup          # where the folder is there already: git -C ~/agent-db-backup fetch --unshallow
git -C ~/agent-db-backup log --oneline                   # one commit a night
git -C ~/agent-db-backup checkout COMMIT
agent-db-backup --restore
```

### Agent monitor

Open `http://<host address>:8080` from a device in your network, or
`https://<host>.<tailnet>.ts.net` over Tailscale, and sign in with the dashboard's
password. It shows Claude Code and Codex. For Antigravity it only shows whether it
runs. The page Architecture draws the machines, the VMs, the agents in
them and the databases they share, from live data. The pages Tools and Jobs list the catalogs, which VM has what, how often each tool
was called, and every run of a job.

### Check and update

| Where | Command | What it shows or does |
|---|---|---|
| VM | `./setup-agent-vm.sh --check` | Tool versions, services, firewall, database login, collector |
| VM | `./setup-agent-auth.sh --check` | Whether Claude Code and Codex are signed in |
| host | `./setup-host-db.sh --check` | Service, listen addresses, logins, collections |
| host | `./setup-host-monitor.sh --check` | Server, addresses, each VM's collector and screen |
| host | `./setup-host-monitor.sh --set-password` | New dashboard password |
| VM | `git pull && ./setup-agent-vm.sh` | Updates the VM |
| host | `git pull && ./setup-host-monitor.sh`, then `--add-vm` per VM | Updates the monitor and the collectors |

Logs: `~/setup-agent-vm.log` in a VM, `journalctl -u agent-monitor` on the host, and
`journalctl --user -u agent-collector` in a VM.

### Good to know

- The monitor's database has no backup. All data is in `/var/lib/mongodb` on the host.
- A VM's login can change and delete everything in `agents`, including other agents'
  entries. The instructions tell the agents not to; nothing enforces it.
- The monitor stores the agents' prompts, answers and tool output. Known forms of
  secrets are removed, which is a filter and not a guarantee.
- The dashboard uses plain HTTP in your network and HTTPS over Tailscale.
- A VM snapshot taken after "Connect a VM" contains that VM's credentials and logins.

## Development

```bash
bash -n bootstrap.sh setup-agent-vm.sh setup-agent-auth.sh setup-host-db.sh scripts/enroll-vm-db.sh \
        setup-host-monitor.sh scripts/enroll-vm-monitor.sh
python3 -m unittest discover -s tests
```

[`CLAUDE.md`](CLAUDE.md) has the conventions and the monitor's own checks.
[`docs/planned.md`](docs/planned.md) lists what is decided but not built.
