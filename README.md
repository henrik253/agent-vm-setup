# agent-vm-setup

A complete guide and two re-runnable scripts that turn fresh **Ubuntu 26.04** VMs into
AI-agent workstations, run from an **Ubuntu 26.04 host laptop** that keeps them alive.

What ends up in each VM:

- **Agents:** Claude Code (native installer), OpenAI Codex CLI, Google Antigravity, Hermes Agent (Nous Research)
- **Browser:** Google Chrome stable `.deb` (Chromium `.deb` from the xtradeb PPA on ARM, never the snap),
  plus a dedicated `~/.hermes-chrome` profile with CDP on `127.0.0.1:9222` wired into Hermes
- **Desktop:** XFCE (`xubuntu-core`) + xrdp, gnome-keyring/libsecret unlocked at RDP login
- **Runtimes & tools:** Node.js LTS via nvm, Python via uv, git, gh, Docker Engine (official repo), ripgrep, fd, jq, tmux, htop
- **System:** swap file, unattended security upgrades, ufw (SSH open, RDP only from private networks + Tailscale, 9222 denied), optional Tailscale

Third-party apt repos that don't publish a 26.04 suite yet automatically fall back to `noble`;
the script lists which ones it did that for.

## Order of operations

| # | Where | What |
|---|---|---|
| 1 | Host | [Keep the laptop awake, autostart the VMs, reach them over SSH](#part-1--host-machine) |
| 2 | Host | [Install the tools the credential step needs](#tools-needed-on-the-host) |
| 3 | VM | [Install git, clone this repo, run `setup-agent-vm.sh`](#part-2--the-vms) |
| 4 | Host → VM | [Copy your SSH key, build the `.env`, transfer and install it](#part-3--subscription-credentials-host--vm) |
| 5 | VM | [Remaining sign-ins, git identity, snapshot](#remaining-sign-ins-in-the-vm) |

Repeat steps 3 to 5 for every VM.

---

## Part 1 — Host machine

Everything in this part runs on the laptop that hosts the VMs, **not** inside a VM.
It assumes Ubuntu 26.04 with GNOME and VMs managed by libvirt (virt-manager, `virsh`).
Notes for GNOME Boxes are included where it differs.

### Keep the laptop awake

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

### Start the VMs with the laptop

```bash
virsh autostart agent-vm1
virsh autostart agent-vm2
virsh list --all --autostart      # verify
```

GNOME Boxes has no autostart; start those VMs manually after a host reboot, or
manage them with virt-manager instead.

### Reach the VMs over SSH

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

`ssh agent-vm1` will work (with the VM password) as soon as Part 2 has installed and
enabled OpenSSH inside the VM. Replace `henrik` with the VM's user.

**Reaching the VMs from other devices or outside your LAN:** install Tailscale in the
VM (`INSTALL_TAILSCALE=1` in Part 2) and run `sudo tailscale up --ssh` inside it.
Every device on your tailnet can then `ssh henrik@agent-vm1` via MagicDNS, no matter
which network the laptop is on. The VM firewall already allows the Tailscale range.

### Tools needed on the host

| Tool | Needed for | Install |
|---|---|---|
| `ssh`, `ssh-copy-id`, `git` | everything | `sudo apt install -y openssh-client git` |
| Claude Code | `claude setup-token` (Part 3) | `curl -fsSL https://claude.ai/install.sh \| bash` |
| Node.js ≥ 20 + Codex CLI | `codex login` (Part 3) | `sudo apt install -y nodejs npm && npm i -g @openai/codex` (or use nvm) |
| `python3` | building the `.env` (Part 3) | preinstalled on Ubuntu |

Only the machine that **builds the `.env`** needs Claude Code and Codex. You can do
that on any machine with a browser and copy the finished `.env` to the host with `scp`.

---

## Part 2 — The VMs

Per VM. Prerequisites: a fresh Ubuntu 26.04 install (desktop or server), a normal user
with `sudo`, network access. **Take a VM snapshot first.**

### 1. Install git and clone this repo

Fresh Ubuntu desktop ships without `git`. In the VM console:

```bash
sudo apt update && sudo apt install -y git curl
git clone https://github.com/henrik253/agent-vm-setup.git ~/agent-vm-setup
cd ~/agent-vm-setup
```

### 2. Run the base setup

Run as your normal user (not root; it calls `sudo` itself). Takes 15–30 minutes:

```bash
INSTALL_TAILSCALE=1 NEW_HOSTNAME=agent-vm1 ./setup-agent-vm.sh
```

| Variable | Default | Meaning |
|---|---|---|
| `INSTALL_TAILSCALE` | `0` | `1` installs Tailscale (you run `sudo tailscale up --ssh` afterwards) |
| `NEW_HOSTNAME` | – | Set the hostname during setup |
| `SWAP_GB` | `6` | Swap file size, only if the VM has < 4 GB swap |
| `NVM_VERSION` | `v0.40.3` | nvm release |
| `CDP_PORT` | `9222` | Chrome remote-debugging port (localhost only) |

OpenSSH is installed and enabled in the first step, so the VM is reachable over SSH
from the host while the rest runs. The script is re-runnable: a second run only fills
gaps and refreshes packages. The full log is in `~/setup-agent-vm.log`.

### 3. Log out/in and verify

Log out and back in once (docker group, PATH), then:

```bash
cd ~/agent-vm-setup && ./setup-agent-vm.sh --check     # tool versions + service status
```

### 4. Copy your SSH key from the host

From the host, while password login still works:

```bash
ssh-copy-id agent-vm1
ssh agent-vm1 true       # should not ask for a password now
```

Optionally disable password login in the VM afterwards:

```bash
echo 'PasswordAuthentication no' | sudo tee /etc/ssh/sshd_config.d/local.conf
sudo systemctl restart ssh
```

### Second VM

Easiest: run Part 2 again on a fresh install with `NEW_HOSTNAME=agent-vm2`.
If you **clone** the first VM instead, boot the clone and run once:

```bash
./setup-agent-vm.sh --reset-identity agent-vm2 && sudo reboot
```

This regenerates hostname, machine-id, SSH host keys, xrdp keys and clears Tailscale
state. Clone *before* signing in to anything (and before Part 3), or sign in again on
the clone. On the host, forget the old host key: `ssh-keygen -R 192.168.122.12`.

---

## Part 3 — Subscription credentials (host → VM)

Provision the VM first (Part 2), then transfer a private `.env` over SSH and run the
separate credential installer **as the same normal user**. This uses your existing
Claude and ChatGPT subscriptions. It does not configure separately billed API keys,
browser website sessions, or the other agents' accounts.

### 1. Prepare credentials on the host

Run once to get a Claude subscription token (browser approval required). The same
token can be used for all VMs:

```bash
claude setup-token
```

For Codex, create a **separate ChatGPT login for each VM** using an isolated local
directory. This prevents multiple VMs from sharing and overwriting the same rotating
refresh-token cache. Complete the browser login on the host:

```bash
CODEX_HOME="$HOME/.codex-agent-vm1" codex -c 'cli_auth_credentials_store="file"' login
```

Create the single transfer file below. Paste the token printed by `claude setup-token`
at the hidden prompt. No secret goes in your shell history or command arguments:

```bash
python3 - <<'PY'
import base64
import getpass
import os
from pathlib import Path

token = getpass.getpass("Claude subscription token: ")
auth = Path.home() / ".codex-agent-vm1" / "auth.json"
encoded = base64.b64encode(auth.read_bytes()).decode("ascii")
fd = os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as stream:
    stream.write(f"CLAUDE_CODE_OAUTH_TOKEN={token}\nCODEX_AUTH_JSON_B64={encoded}\n")
print("Created private .env")
PY
```

For the second VM repeat the `codex login` with `CODEX_HOME="$HOME/.codex-agent-vm2"`
and build a second file (change the `auth` path and the output name).

The format is also shown in [credentials.env.example](credentials.env.example).
Base64 is only an encoding; the whole `.env` is secret. The installer accepts plain
`KEY=value`, quoted values, or `export KEY=value` lines. It never sources or evaluates
the input. Both credentials are required; unrelated keys are rejected.

### 2. Transfer and install over SSH

From the host, using the SSH alias from Part 1:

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
- Uses `0700` directories and `0600` files and never prints CLI authentication output
  or credential values. API credentials in the input, environment, or Claude settings
  are rejected instead of silently selecting API billing.
- Runs both CLIs' local authentication status checks. A failed check exits nonzero,
  leaving installed files in place for diagnosis. It makes no model request, so these
  checks do **not** prove server-side validity, remaining quota, or paid plan access.

No `sudo` is needed. The shell entrypoint loads nvm so Codex is found even in
noninteractive SSH sessions. Python 3.11+ is required (installed by the base setup on
Ubuntu 26.04). Restart existing agent processes after changing credentials.

### 3. Check or renew later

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

---

## Remaining sign-ins in the VM

### Git identity and GitHub

Git is installed by Part 2 but has no identity yet. In the VM:

```bash
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
git config --global init.defaultBranch main
gh auth login            # GitHub.com -> HTTPS -> login with a web browser
gh auth setup-git        # use gh as the git credential helper
```

Use a dedicated GitHub account or a fine-grained token for the agents if you don't
want them acting as you.

### Everything else

| Tool | How |
|---|---|
| Claude Code | Part 3, or `claude auth login` |
| Codex | Part 3, or `codex login --device-auth` |
| Antigravity | open over RDP → Google sign-in |
| Hermes | `hermes setup` / `hermes model`, then `/browser status` |
| Chrome | sign in to sites in the "Hermes Chrome" window (use a dedicated account) |
| Tailscale | `sudo tailscale up --ssh` |

Remote Desktop: connect to `<vm-ip>:3389` and log in as the VM user. Log out of any
local console desktop session for that user first — xrdp can't share it.

> Docker-published ports bypass ufw — bind them to `127.0.0.1` unless you mean to expose them.

Finally, **take the post-setup VM snapshot.**

## Development checks

```bash
bash -n setup-agent-vm.sh setup-agent-auth.sh
python3 -m unittest discover -s tests -v
```

Tests use temporary homes and fake CLIs, never your real credentials or model APIs.
