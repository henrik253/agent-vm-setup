# agent-vm-setup

A complete guide and a set of re-runnable scripts that turn fresh **Ubuntu 26.04 Desktop** VMs
into AI-agent workstations, run from an **Ubuntu 26.04 host laptop** that keeps them alive
and holds the database the agents share.

The guide has two halves, one for each kind of machine:

- **[Host machine](#host-machine):** the laptop with Ubuntu installed directly on it. It
  runs the VMs, the shared database and the agent monitor.
- **[Agent machine](#agent-machine):** each VM. The agents work in it.

What ends up in each agent machine:

- **Agents:** Claude Code (native installer), OpenAI Codex CLI, Google Antigravity, Hermes Agent (Nous Research)
- **Browser:** Google Chrome stable `.deb` (Chromium `.deb` from the xtradeb PPA on ARM, never the snap),
  plus a dedicated `~/.hermes-chrome` profile with CDP on `127.0.0.1:9222` wired into Hermes,
  started on demand from the app menu
- **Runtimes & tools:** Node.js LTS via nvm, Python via uv, git, gh, ripgrep, fd, jq, tmux, htop
- **System:** swap file, unattended security upgrades, ufw (SSH open, all other inbound denied), optional Tailscale
- **Shared database:** `mongosh` and the `agent-db` command, signed in to a MongoDB on the
  host that all agents write to ([Host 5](#host-5--shared-database))
- **Agent monitor (optional):** a collector that reports what the agents do to a dashboard
  on the host ([Host 8](#host-8--agent-monitor))

The VM's existing desktop is used as it is. No second desktop, remote-desktop server or
Docker is installed.

Third-party apt repos that don't publish a 26.04 suite yet automatically fall back to `noble`;
the script lists which ones it did that for.

## Order of operations

| # | Where | What |
|---|---|---|
| 1 | Host | [Keep the laptop awake](#host-1--keep-the-laptop-awake), [autostart the VMs](#host-2--start-the-vms-with-the-laptop), [reach them over SSH](#host-3--reach-the-vms-over-ssh) |
| 2 | Host | [Get this repo and the tools](#host-4--this-repo-and-the-tools), [install the shared database](#host-5--shared-database) |
| 3 | Agent | [Run `bootstrap.sh`](#agent-1--bootstrap); [Claude Code installs the rest](#agent-2--claude-code-installs-the-rest) |
| 4 | Host | [Connect the VM: SSH key, subscription credentials, database login](#host-6--connect-a-vm) |
| 5 | Agent | [Verify](#agent-3--log-outin-and-verify), [remaining sign-ins, snapshot](#agent-4--remaining-sign-ins) |
| 6 | Host | Optional: [install the agent monitor and add the VMs to it](#host-8--agent-monitor) |

Steps 1 and 2 are done once. Repeat steps 3 to 5 for every VM. Step 6 can be done at any
time after that.

---

## Host machine

Everything in this half runs on the laptop that hosts the VMs, **not** inside a VM.
It assumes Ubuntu 26.04 with GNOME and VMs managed by libvirt (virt-manager, `virsh`).
Notes for GNOME Boxes are included where it differs.

### Host 1 — Keep the laptop awake

The VMs only run while the host does. By default GNOME suspends on idle, the lid
switch suspends, and the GDM login screen suspends after 20 minutes when nobody is
logged in. Turn all of that off:

```bash
# GNOME session: never auto-suspend
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type 'nothing'

# Lid closed: keep running
sudo mkdir -p /etc/systemd/logind.conf.d
sudo tee /etc/systemd/logind.conf.d/no-lid-sleep.conf >/dev/null <<'EOF'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
EOF
sudo systemctl restart systemd-logind

# Block suspend/hibernate system-wide, including the GDM login screen
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

Keep the laptop on mains power. Screen blanking is fine and can stay on.

### Host 2 — Start the VMs with the laptop

```bash
virsh autostart agent-vm1
virsh autostart agent-vm2
virsh list --all --autostart      # verify
```

GNOME Boxes has no autostart; start those VMs manually after a host reboot, or
manage them with virt-manager instead.

### Host 3 — Reach the VMs over SSH

With libvirt's default NAT network (`virbr0`, `192.168.122.0/24`) the host reaches
every VM directly. Find the addresses:

```bash
virsh net-dhcp-leases default
# or, inside a VM:
hostname -I
```

Give each VM a fixed address so the SSH config below stays valid:

```bash
virsh net-update default add ip-dhcp-host \
  "<host mac='52:54:00:xx:xx:xx' name='agent-vm1' ip='192.168.122.11'/>" --live --config
```

(`virsh domiflist agent-vm1` shows the MAC.)

> **GNOME Boxes:** VMs created in Boxes use user-mode networking (`10.0.2.x`); the host
> cannot open connections into them. Either move the VM to the libvirt `default`
> network or use Tailscale (below), which works regardless of the network mode.

Add host aliases once:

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

`ssh agent-vm1` will work (with the VM password) as soon as the VM's setup
([Agent 2](#agent-2--claude-code-installs-the-rest)) has installed and enabled OpenSSH inside it. Replace `henrik` with the VM's user.

**Reaching the VMs from other devices or outside your LAN:** install Tailscale in the
VM (`INSTALL_TAILSCALE=1` in [Agent 1](#agent-1--bootstrap)) and run `sudo tailscale up --ssh` inside it.
Every device on your tailnet can then `ssh henrik@agent-vm1` via MagicDNS, no matter
which network the laptop is on. SSH is already open in the VM firewall.

### Host 4 — This repo and the tools

The host needs this repo for the database and for connecting the VMs:

```bash
sudo apt install -y openssh-client git
git clone https://github.com/henrik253/agent-vm-setup.git ~/agent-vm-setup
```

| Tool | Needed for | Install |
|---|---|---|
| `ssh`, `ssh-copy-id`, `git` | everything | `sudo apt install -y openssh-client git` |
| Claude Code | `claude setup-token` (Host 6) | `curl -fsSL https://claude.ai/install.sh \| bash` |
| Node.js ≥ 20 + Codex CLI | `codex login` (Host 6) | `sudo apt install -y nodejs npm && sudo npm i -g @openai/codex` (with nvm instead, no `sudo`) |
| `python3` | building the `.env` (Host 6) | preinstalled on Ubuntu |

Only the machine that **builds the `.env`** needs Claude Code and Codex. You can do
that on any machine with a browser and copy the finished `.env` to the host with `scp`.

### Host 5 — Shared database

One MongoDB runs on the host. The agents in every VM write to it, so each can see what
the others have already done. It is also the place for data they collect for you, for
example which jobs were applied to, when, and by which agent.

```bash
cd ~/agent-vm-setup && ./setup-host-db.sh
```

| Variable | Default | Meaning |
|---|---|---|
| `DB_BRIDGE` | `virbr0` | Host interface on which the VMs reach the host. Remembered after the first run |
| `DB_CACHE_GB` | `0.5` | MongoDB's memory cache. Left alone it takes about half the host's RAM, which the VMs need |
| `MONGO_VERSION` | `9.0` | MongoDB release series; 9.0 is the first with packages for Ubuntu 26.04 |

The script is re-runnable. It sets up:

- **MongoDB 9.0** from MongoDB's own apt repo, started at boot.
- **Where it listens:** on `127.0.0.1` and on the bridge address (`192.168.122.1`), so
  the host and the VMs reach it and your LAN does not. If `ufw` is active on the host,
  port 27017 is opened on the bridge interface only.
- **Logins:** nothing can be read or written without one. The `admin` password is
  generated and stored on the host in `~/.config/agent-vm/host-db-admin.env` (mode
  `0600`). Keep that file; it is the only copy.
- **A replica set with one member.** That is what makes transactions over several
  documents work.

The VMs have to sit on a libvirt network (Host 3). VMs on GNOME Boxes' user-mode
networking are not covered.

### Host 6 — Connect a VM

Once per VM, after the VM has finished its setup
([Agent 2](#agent-2--claude-code-installs-the-rest)). Everything here is typed on the
host and reaches into the VM over SSH.

#### SSH key

From the host, while password login still works:

```bash
ssh-copy-id agent-vm1
ssh agent-vm1 true       # should not ask for a password now
```

Optionally disable password login in the VM afterwards. The `00-` prefix matters: sshd
uses the first value it reads, so the file has to sort before any other drop-in:

```bash
echo 'PasswordAuthentication no' | sudo tee /etc/ssh/sshd_config.d/00-local.conf
sudo systemctl restart ssh
```

#### Subscription credentials

Transfer a private `.env` over SSH and run the
separate credential installer **as the same normal user**. This uses your existing
Claude and ChatGPT subscriptions, and can sign `gh` in with a GitHub token at the same
time. It does not configure separately billed API keys, browser website sessions, or
the other agents' accounts.

**1. Prepare the credentials on the host**

Run once to get a Claude subscription token (browser approval required). The same
token can be used for all VMs:

```bash
claude setup-token
```

For Codex, create a **separate ChatGPT login for each VM** using an isolated local
directory. This prevents multiple VMs from sharing and overwriting the same rotating
refresh-token cache. Complete the browser login on the host. The directory has to exist
first; Codex refuses a `CODEX_HOME` that does not:

```bash
mkdir -p "$HOME/.codex-agent-vm1"
CODEX_HOME="$HOME/.codex-agent-vm1" codex -c 'cli_auth_credentials_store="file"' login
```

Optional: a GitHub token, so `gh` and `git push` work in the VM without `gh auth login`.
Create a classic token at <https://github.com/settings/tokens> with the scopes `repo`,
`read:org` and `gist`. A fine-grained token is accepted too, but `gh` then only works for
the repositories that token covers. Use a dedicated GitHub account if you don't want the
agents acting as you.

Create the single transfer file below. Paste the token printed by `claude setup-token`
at the first hidden prompt, and the GitHub token at the second (or press Enter to skip
it). No secret goes in your shell history or command arguments:

```bash
python3 - <<'PY'
import base64
import getpass
import os
from pathlib import Path

token = getpass.getpass("Claude subscription token: ").strip()
github = getpass.getpass("GitHub token for gh (Enter to skip): ").strip()
auth = Path.home() / ".codex-agent-vm1" / "auth.json"
encoded = base64.b64encode(auth.read_bytes()).decode("ascii")
lines = [f"CLAUDE_CODE_OAUTH_TOKEN={token}", f"CODEX_AUTH_JSON_B64={encoded}"]
if github:
    lines.append(f"GH_TOKEN={github}")
fd = os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as stream:
    stream.write("\n".join(lines) + "\n")
print("Created private .env")
PY
```

For the second VM repeat the `codex login` with `CODEX_HOME="$HOME/.codex-agent-vm2"`
and build a second file (change the `auth` path and the output name).

The format is also shown in [credentials.env.example](credentials.env.example).
Base64 is only an encoding; the whole `.env` is secret. The installer accepts plain
`KEY=value`, quoted values, or `export KEY=value` lines. It never sources or evaluates
the input. Both subscription credentials are required, `GH_TOKEN` is optional, and
unrelated keys are rejected.

**2. Transfer and install over SSH**

From the host, using the SSH alias from Host 3:

```bash
ssh agent-vm1 'umask 077; mkdir -p ~/.config/agent-vm; chmod 700 ~/.config/agent-vm; cat > ~/.config/agent-vm/credentials.env; chmod 600 ~/.config/agent-vm/credentials.env' < .env
ssh agent-vm1 'cd ~/agent-vm-setup && ./setup-agent-auth.sh ~/.config/agent-vm/credentials.env'
```

Adjust `~/agent-vm-setup` if you cloned to another directory. If the VM only has the
single downloaded `setup-agent-vm.sh` instead of a clone, fetch the installer there first:

```bash
# On the VM, in the same directory as setup-agent-vm.sh:
mkdir -p scripts
curl -fsSLo setup-agent-auth.sh https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/setup-agent-auth.sh
curl -fsSLo scripts/setup_agent_auth.py https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/scripts/setup_agent_auth.py
chmod +x setup-agent-auth.sh
```

The installer:

- Stores the Claude token in the user settings' `env` block, so plain `claude` works
  in new SSH and desktop sessions without sourcing `.env`.
- Installs Codex's ChatGPT `auth.json`, selects file-based credential storage, and
  sets `forced_login_method = "chatgpt"`. Existing unrelated settings are preserved;
  conflicting explicit login/provider settings must be corrected first.
- With `GH_TOKEN` in the input, signs `gh` in and makes it the git credential helper
  (`gh auth setup-git`). The token is stored in gh's private `hosts.yml` rather than the
  desktop keyring, so it also works over SSH and for agents started outside the desktop.
- Uses `0700` directories and `0600` files and never prints CLI authentication output
  or credential values. API credentials in the input, environment, or Claude settings
  are rejected instead of silently selecting API billing.
- Runs both CLIs' local authentication status checks. A failed check exits nonzero,
  leaving installed files in place for diagnosis. It makes no model request, so these
  checks do **not** prove server-side validity, remaining quota, or paid plan access.

No `sudo` is needed. The shell entrypoint loads nvm so Codex is found even in
noninteractive SSH sessions. Python 3.11+ is required (installed by the base setup on
Ubuntu 26.04). Restart existing agent processes after changing credentials.

**3. Check or renew later**

These run in the VM, in `~/agent-vm-setup`:

```bash
./setup-agent-auth.sh --check
./setup-agent-auth.sh /path/to/new.env
# Only when intentionally replacing the Codex login with a freshly authorized one:
./setup-agent-auth.sh --replace-codex-auth /path/to/new.env
```

Reruns update the Claude token but keep an existing valid-shaped Codex ChatGPT cache
because Codex refreshes it during use. For renewal, authorize a new dedicated login,
make a new transfer file, and use `--replace-codex-auth`. Stop running Codex processes
before replacing their cache. Don't repeatedly distribute an old `.env` to running VMs.

Claude's setup token currently lasts one year and is limited to model requests;
Remote Control and claude.ai connectors require the regular login flow. Codex manages
its cached token refreshes; a revoked or unrefreshable login still needs authorization
again. Subscription usage limits continue to apply across your VMs.

After successful installation, remove the transfer copies of `.env` from the host and
VM if you no longer need them, or store them in your secrets manager. Take reusable
VM snapshots **before** credentials are installed; identity reset does not clear agent
credentials. Never commit `.env`, `auth.json`, or a token-bearing Claude settings file.

Official references: [Claude subscription tokens](https://code.claude.com/docs/en/authentication#generate-a-long-lived-token)
and [Codex authentication and headless login](https://learn.chatgpt.com/docs/auth).

#### Database login

```bash
cd ~/agent-vm-setup
./setup-host-db.sh --add-vm agent-vm1
./setup-host-db.sh --add-vm agent-vm2
```

`--add-vm NAME [SSH_TARGET]` connects to the SSH alias `NAME` unless you give another
target. For each VM it:

- Creates a database login named after the VM, with read and write access to the
  database `agents` and to nothing else. (The [agent monitor](#host-8--agent-monitor),
  if you install it, also lets the login add to the monitor's database, not read it.)
- Stores the connection string in the VM as `~/.config/agent-vm/db.env` (mode `0600`).
  The password is never shown.
- Installs the `agent-db` command in the VM and writes one entry to the work log through
  it. That proves the VM reaches the host and may write.
- Tells each agent about the database, in the file that agent reads on every start: a
  marked block in `~/.claude/CLAUDE.md` (Claude Code), `~/.codex/AGENTS.md` (Codex) and
  `~/.gemini/AGENTS.md` (Antigravity), and a skill in `~/.hermes/skills/shared-database/`
  (Hermes has no global instruction file). Everything else in those files is kept.

Run it again at any time to renew a VM's password. After cloning a VM, run it with the
clone's name, so that the clone gets a login of its own.

**A VM that was set up before the database existed** has no `mongosh` yet. This installs
only that and changes nothing else in the VM:

```bash
cd ~/agent-vm-setup && git pull && ./setup-agent-vm.sh --db-client
```

A full `./setup-agent-vm.sh` run installs it too, but also does everything described in
[Updating a VM set up with an earlier version](#updating-a-vm-set-up-with-an-earlier-version).

### Host 7 — Look at the data and check

```bash
./setup-host-db.sh --shell          # mongosh as admin, on the database "agents"
./setup-host-db.sh --shell --eval 'db.job_applications.find({status: "applied"})'
./setup-host-db.sh --check          # service, listen addresses, logins, collections
```

Inside a VM, `./setup-agent-vm.sh --check` shows whether that VM is signed in and the
host answers.

Limits to know:

- A VM login can read, change and delete everything in `agents`, including what other
  agents wrote. The instructions tell the agents not to; nothing enforces it.
- There is no backup. The data is in `/var/lib/mongodb` on the host.
- The connection between a VM and the host is not encrypted. It runs over the virtual
  bridge and never leaves the laptop.
- A VM snapshot taken after the VM got its database login contains that login.

### Host 8 — Agent monitor

A web dashboard on the host that shows what the agents are doing right now: which
sessions run in which VM, every step as it happens, the whole conversations, the VMs'
screens, the token use over time, and the work log and claims from the shared database.
It needs the shared database ([Host 5](#host-5--shared-database)).

```bash
cd ~/agent-vm-setup && ./setup-host-monitor.sh
```

The script first asks for a password for the dashboard (at least 10 characters) and then
runs for a few minutes without further questions. At the end it prints the addresses.

| Variable | Default | Meaning |
|---|---|---|
| `MONITOR_PORT` | `8080` | Port of the dashboard |
| `MONITOR_BIND` | `0.0.0.0` | `0.0.0.0`: reachable in your network and over Tailscale. `127.0.0.1`: over Tailscale only, for when the laptop is in a network you do not trust |
| `MONITOR_RETENTION_DAYS` | `30` | How long the agents' steps are kept. Token counts are kept for 180 days |
| `MONITOR_LIBVIRT_URI` | `qemu:///system` | Where `virsh` finds the VMs |
| `MONITOR_VM_DOMAINS` | empty | Only if a VM's name in libvirt differs from its VM name: `agent-vm1=ubuntu26.04,agent-vm2=second` |
| `INSTALL_TAILSCALE` | `0` | `1` installs Tailscale if it is missing |
| `MONITOR_PASSWORD` | | The dashboard's password, instead of being asked for it |

The first five are remembered after the first run. The script is re-runnable; run it
again after `git pull` to update the monitor. It sets up:

- **The server,** started at boot as the service `agent-monitor`. It runs as your user
  and from this checkout (`monitor/`), so do not move or delete the checkout. `uv` and
  Node.js (through nvm) are installed if they are missing. Node.js only builds the web
  app.
- **A database of its own,** `agents_monitor`, in the host's MongoDB. The server gets a
  database login, `_monitor`, that may read `agents` and not change it.
- **Settings** in `~/.config/agent-vm/monitor.env` (mode `0600`): that login, a hash of
  the dashboard's password and the key that signs the sign-in cookies.
- **Who gets in:** one password, the same on every address. After five wrong attempts
  from one device, that device waits. The agent VMs are refused: the server answers no
  request that comes from the VMs' network. If `ufw` is active, the port is opened for
  private address ranges only (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) and
  denied on the VM bridge.
- **Tailscale,** if the host is signed in to a tailnet: `tailscale serve` offers the
  dashboard at `https://<host>.<tailnet>.ts.net`, with a certificate and to your tailnet
  only. HTTPS certificates have to be enabled for the tailnet (admin console, DNS).

#### Add the VMs

```bash
./setup-host-monitor.sh --add-vm agent-vm1
./setup-host-monitor.sh --add-vm agent-vm2
```

`--add-vm NAME [SSH_TARGET]` connects to the SSH alias `NAME` unless you give another
target. The VM needs its database login first ([Host 6](#database-login)). For each VM
it:

- Lets the VM's database login add to `agents_monitor`. The login cannot read or delete
  there, so the agents in one VM cannot read the conversations of another VM through
  `agent-db`.
- Copies the collector from this checkout into the VM
  (`~/.local/share/agent-monitor/collector`) and starts it as a service of your user,
  `agent-collector`. It keeps running when nobody is logged in.
- Turns off screen blanking and the automatic screen lock in the VM's desktop. A blanked
  or locked screen would show nothing on the dashboard.
- Waits until the collector's first report has arrived.

The collector reads the session logs that Claude Code and Codex write anyway
(`~/.claude/projects`, `~/.codex/sessions`). It changes nothing in them and nothing in
the agents' configuration. If the host is off, it continues later where it stopped.
Run `--add-vm` again after `git pull` to update a VM's collector.

#### What the dashboard shows

| Page | What it shows |
|---|---|
| Overview | Each VM with its screen. For each agent: the current session, what it is doing and since when, and its token use during the last hour |
| Live feed | Every step of every agent as it happens |
| Sessions | All sessions, with search. A session opens as the whole conversation, with tool calls, their results and subagents |
| Usage | Tokens over time, split by agent, VM, model or kind of token. Click a bar to list the sessions behind it. Also Codex's 5-hour and weekly limits |
| Screens | The VMs' screens, refreshed every 2 seconds |
| Worklog | The work log and the claims from the shared database |

#### Check, password, messages

```bash
./setup-host-monitor.sh --check          # service, addresses, database, each VM's collector and screen
./setup-host-monitor.sh --set-password   # new password; everyone has to sign in again
journalctl -u agent-monitor -n 50        # the server's messages
```

In a VM: `./setup-agent-vm.sh --check` shows whether the collector runs, and
`journalctl --user -u agent-collector -n 50` shows its messages.

Limits to know:

- **Hermes and Antigravity are not followed yet.** The overview only says whether they
  are running; what they do is visible on the VM's screen. Hermes is planned next.
  Antigravity writes no token counts anywhere that other software may read.
- **The status is an estimate** from the logs and the process list. An agent that waits
  for you to approve a tool call looks the same as one whose tool runs for a long time.
- **What is stored:** the agents' prompts, answers and tool output, at most 8 KB per
  step, with known forms of secrets removed (database passwords, API keys, tokens).
  That is a filter and not a guarantee: whatever an agent prints can end up in
  `agents_monitor` on the host.
- **Not an audit log.** The collector runs as the same user as the agents. An agent can
  stop it or write false records.
- **Plain HTTP in your network.** Others in the same network could read the password
  and the pages as they pass. Over Tailscale the connection is encrypted. In a network
  you do not trust, run the script with `MONITOR_BIND=127.0.0.1`.
- **Screens come from libvirt.** Your user has to be allowed to use
  `virsh -c qemu:///system` (group `libvirt`). VMs in GNOME Boxes are not covered.

---

## Agent machine

Everything in this half runs inside a VM. Prerequisites: a fresh Ubuntu 26.04 Desktop
install, a normal user with `sudo`, network access. **Take a VM snapshot first.**

### Agent 1 — Bootstrap

A fresh Ubuntu Desktop has `wget`, but neither `git` nor `curl`. So the first step is a
single downloaded script. In the VM's terminal, as your normal user (not root):

```bash
wget https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/bootstrap.sh
INSTALL_TAILSCALE=1 NEW_HOSTNAME=agent-vm1 bash bootstrap.sh
```

`bootstrap.sh` asks for your password once and then:

1. Installs `git` and `curl`.
2. Clones this repo to `~/agent-vm-setup`. It is a real git checkout rather than a
   download, because repairs get committed in it.
3. Installs Claude Code and signs it in with your Claude subscription. A browser opens
   for that. If none does, open the link it shows on any device and paste the code back
   into the terminal.
4. Gives your user `sudo` without a password until the script ends, because Claude Code
   cannot type one. The rule is `/etc/sudoers.d/agent-vm-bootstrap`. The script removes
   it when it ends, also when it fails or you interrupt it.
5. Starts Claude Code in the repo and hands it the rest of the installation.

| Variable | Default | Meaning |
|---|---|---|
| `INSTALL_TAILSCALE` | `0` | `1` installs Tailscale (you run `sudo tailscale up --ssh` afterwards) |
| `NEW_HOSTNAME` | – | Set the hostname during setup |
| `SWAP_GB` | `6` | Swap file size, only if the VM has < 4 GB swap |
| `NVM_VERSION` | `v0.40.3` | nvm release |
| `CDP_PORT` | `9222` | Chrome remote-debugging port (localhost only) |
| `MONGO_VERSION` | `9.0` | Release series of `mongosh`, the client for the shared database |
| `CLAUDE_PERMISSION_MODE` | `auto` | What Claude Code may do without asking you. `auto`: a built-in safety check judges each action. `manual`: it asks before every command |
| `REPO_URL` | this repo on GitHub | Where the checkout comes from |
| `REPO_DIR` | `~/agent-vm-setup` | Where the checkout goes |

The script is re-runnable: run `bash bootstrap.sh` again to continue an installation
that was interrupted.

### Agent 2 — Claude Code installs the rest

Claude Code works from [`CLAUDE.md`](CLAUDE.md). That file tells it to:

- Run `./setup-agent-vm.sh` and follow its log. This takes 10 to 30 minutes.
- When a step fails, find the cause, repair the script itself instead of patching this
  one VM by hand, and run it again.
- Commit every repair on its own, with the failure and the fix in the message.
- Never get a step to pass by dropping a safeguard: package signature checks, the
  firewall, the localhost-only debugging port, private credential files.
- Leave your sign-ins and the host's steps to you.

What you do meanwhile:

- On its first start Claude Code may ask for a colour theme and whether you trust the
  folder. If it then waits with an empty prompt, type `install this VM`.
- If no git identity is set, it asks you for a name and an email before its first commit.
- If Claude Code does not start in auto mode, run `bootstrap.sh` again with
  `CLAUDE_PERMISSION_MODE=manual` and approve its commands one by one.
- When it reports that it is done, leave it with `/exit`.

`bootstrap.sh` then removes the passwordless `sudo`, prints the state of the VM
(`./setup-agent-vm.sh --check`) and lists the repairs that are committed but not yet on
GitHub.

`setup-agent-vm.sh` installs and enables OpenSSH in its first step, so the VM is
reachable over SSH from the host while the rest runs. It is re-runnable: a second run
only fills gaps and refreshes packages. Its full log is in `~/setup-agent-vm.log`.

**Getting the repairs to the next VM.** The next VM clones from GitHub, so it only gets
what has been pushed. Pushing needs `gh` to be signed in on this VM, which it is once
[Host 6](#host-6--connect-a-vm) has installed a `GH_TOKEN` that may write to this repo,
or after `gh auth login`. Look at the commits before they go to `main`:

```bash
cd ~/agent-vm-setup
git log -p @{upstream}..      # what Claude Code changed
git push
```

**Without Claude Code.** You can run the setup yourself instead:

```bash
sudo apt update && sudo apt install -y git curl
git clone https://github.com/henrik253/agent-vm-setup.git ~/agent-vm-setup
cd ~/agent-vm-setup
INSTALL_TAILSCALE=1 NEW_HOSTNAME=agent-vm1 ./setup-agent-vm.sh
```

Run it as your normal user (not root; it calls `sudo` itself). It takes the same
variables, except the last three in the table.

### Agent 3 — Log out/in and verify

Log out and back in once so new terminals pick up `PATH`, then:

```bash
cd ~/agent-vm-setup && ./setup-agent-vm.sh --check     # tool versions + service status
```

Now connect the VM from the host: [Host 6](#host-6--connect-a-vm).

### Agent 4 — Remaining sign-ins

#### Git identity and GitHub

Git has no identity yet, unless Claude Code asked you for one during the setup. In the VM:

```bash
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
git config --global init.defaultBranch main
```

If the `.env` from Host 6 carried a `GH_TOKEN`, `gh` is already signed in. Otherwise:

```bash
gh auth login            # GitHub.com -> HTTPS -> login with a web browser
gh auth setup-git        # use gh as the git credential helper
```

Use a dedicated GitHub account for the agents if you don't want them acting as you.

#### Everything else

| Tool | How |
|---|---|
| Claude Code | signed in by `bootstrap.sh`; Host 6 adds the long-lived token |
| Codex | Host 6, or `codex login --device-auth` |
| Antigravity | open it from the app menu → Google sign-in |
| Hermes | `hermes model` → **ChatGPT or Codex Subscription**, then `/browser status` |
| Chrome | start "Hermes Chrome" from the app menu when Hermes should browse, and sign in to the sites it should use (use a dedicated account) |
| Tailscale | `sudo tailscale up --ssh` |
| Shared database | Host 6, from the host: `./setup-host-db.sh --add-vm agent-vm1` |

Hermes uses your ChatGPT plan here. It can import the Codex login that Host 6 installed;
if it does not offer that, it shows a device code to approve in any browser. Should
Codex and Hermes ever sign each other out (they would be sharing one rotating login),
give Hermes its own with `hermes auth add openai-codex`. `hermes setup` is the full
wizard if you want a different provider.

Finally, **take the post-setup VM snapshot.**

### How the agents use the shared database

Inside a VM, `agent-db` is `mongosh`, already signed in to the database `agents`:

```bash
agent-db --eval 'db.worklog.find().sort({ts: -1}).limit(20)'      # what has been done so far
agent-db --eval 'db.worklog.insertOne({ts: new Date(), vm: "agent-vm1", agent: "codex", project: "website", summary: "Fixed the contact form"})'
```

The instructions that arrive with the database login ([Host 6](#host-6--connect-a-vm)) tell the agents to read the work log before they start
shared work and to add an entry when they finish. Other data goes in collections of
its own.

**Writes are atomic.** A single `insertOne` or `updateOne` happens completely or not at
all, also when several agents write at the same moment. To make sure only one agent does
a thing, the agent inserts a document with that thing as `_id` before it starts: MongoDB
accepts exactly one such insert and refuses every other with a duplicate key error. For
job applications:

```bash
# Claim the job first. If this fails with E11000, another agent already has it.
agent-db --eval 'db.job_applications.insertOne({_id: "https://example.com/jobs/123", company: "Example GmbH", status: "applying", ts: new Date(), vm: "agent-vm1", agent: "claude-code"})'
# ... apply ...
agent-db --eval 'db.job_applications.updateOne({_id: "https://example.com/jobs/123"}, {$set: {status: "applied", applied_at: new Date()}})'
```

Changes that span several documents can run in a transaction (`session.withTransaction`).

### Second VM

Easiest: a fresh install, then [Agent 1](#agent-1--bootstrap) again with
`NEW_HOSTNAME=agent-vm2`. It starts from every repair that the first VM pushed.
If you **clone** the first VM instead, boot the clone and run once:

```bash
./setup-agent-vm.sh --reset-identity agent-vm2 && sudo reboot
```

This regenerates hostname, machine-id and SSH host keys, and clears Tailscale
state. Clone *before* signing in to anything (and before [Host 6](#host-6--connect-a-vm)), or sign in again on
the clone. On the host, forget the old host key: `ssh-keygen -R 192.168.122.12`.

### Updating a VM set up with an earlier version

Earlier versions of the script also installed Docker, an XFCE desktop and xrdp. On such
a VM, take a snapshot, then pull the repo and run the script again. Do it over SSH or
from the VM's GNOME desktop, not from an XFCE or xrdp session:

```bash
cd ~/agent-vm-setup && git pull && ./setup-agent-vm.sh
```

That run:

- **Removes Docker:** the packages, the apt source and your user's `docker` group
  membership. `/var/lib/docker` and `/var/lib/containerd` are deleted only if Docker held
  no containers, images or volumes; otherwise they are kept and the script prints the
  command to delete them.
- **Removes XFCE and xrdp:** the packages and everything apt installed only for them
  (`apt-get purge --autoremove`, which also takes any other package apt already
  considered unused), plus the `~/.xsession`, the `~/.xsessionrc` lines and the polkit
  rule the old script wrote. If lightdm had become the login screen, GDM is made the
  login screen again. Your XFCE settings in `~/.config/xfce4` stay.
- Closes the RDP port in the firewall.
- Stops "Hermes Chrome" from starting at every login.

The script recognizes its own installs by files only it wrote (Docker's apt source, the
xrdp polkit rule), so a Docker or XFCE you set up any other way is left alone.

**Reboot afterwards.** Parts of the removed software stay active until then.

The XFCE/xrdp removal is put off in three cases. Each one is listed under "Warnings" at
the end of the run:

| Case | What the script does | What you do |
|---|---|---|
| lightdm (the XFCE login screen) is running | Makes GDM the login screen for the next boot, removes nothing yet | Reboot, run the script again |
| The run was started inside an XFCE or xrdp session | Removes nothing | Run it again over SSH or from GNOME |
| GNOME is missing, or apt's dry run shows the removal would take GNOME with it | Leaves XFCE and xrdp installed | Nothing; XFCE is this VM's desktop |

---

## Development checks

```bash
bash -n bootstrap.sh setup-agent-vm.sh setup-agent-auth.sh setup-host-db.sh scripts/enroll-vm-db.sh \
        setup-host-monitor.sh scripts/enroll-vm-monitor.sh
python3 -m unittest discover -s tests -v
```

Tests use temporary homes and fake CLIs, never your real credentials, model APIs or a
real database.

The agent monitor (`monitor/`) has three parts with their own tools. The tests above
cover the collector and the installation scripts, and the server as far as it runs
without its packages. With them, 13 more tests run:

```bash
(cd monitor/server && uv sync --locked) && monitor/server/.venv/bin/python -m unittest tests.test_monitor_server
(cd monitor/web && npm ci && npm run build)      # type check and build of the web app
(cd monitor/collector && uv run python -m agent_collector --summary)   # dry run: what it would report from this machine
```
