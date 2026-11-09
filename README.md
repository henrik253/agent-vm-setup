# agent-vm-setup

One re-runnable script that turns a fresh **Ubuntu 26.04** VM into an AI-agent workstation:

- **Agents:** Claude Code (native installer), OpenAI Codex CLI, Google Antigravity, Hermes Agent (Nous Research)
- **Browser:** Google Chrome stable `.deb` (Chromium `.deb` from the xtradeb PPA on ARM, never the snap),
  plus a dedicated `~/.hermes-chrome` profile with CDP on `127.0.0.1:9222` wired into Hermes
- **Desktop:** XFCE (`xubuntu-core`) + xrdp, gnome-keyring/libsecret unlocked at RDP login
- **Runtimes & tools:** Node.js LTS via nvm, Python via uv, gh, Docker Engine (official repo), git, ripgrep, fd, jq, tmux, htop
- **System:** swap file, unattended security upgrades, ufw (SSH open, RDP only from private networks + Tailscale, 9222 denied), optional Tailscale

Third-party apt repos that don't publish a 26.04 suite yet automatically fall back to `noble`;
the script lists which ones it did that for.

## Usage

Take a VM snapshot first. Run as your normal user (not root):

```bash
curl -fsSLO https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/setup-agent-vm.sh
chmod +x setup-agent-vm.sh
INSTALL_TAILSCALE=1 NEW_HOSTNAME=agent-vm1 ./setup-agent-vm.sh
```

Then log out/in once (docker group, PATH) and verify:

```bash
./setup-agent-vm.sh --check     # tool versions + service status
```

| Variable | Default | Meaning |
|---|---|---|
| `INSTALL_TAILSCALE` | `0` | `1` installs Tailscale (you run `sudo tailscale up`) |
| `NEW_HOSTNAME` | – | Set the hostname during setup |
| `SWAP_GB` | `6` | Swap file size, only if the VM has < 4 GB swap |
| `NVM_VERSION` | `v0.40.3` | nvm release |
| `CDP_PORT` | `9222` | Chrome remote-debugging port (localhost only) |

## Second VM

Easiest: run the same script on a fresh install. If you clone instead, boot the clone and run once:

```bash
./setup-agent-vm.sh --reset-identity agent-vm2 && sudo reboot
```

This regenerates hostname, machine-id, SSH host keys, xrdp keys and clears Tailscale state.
Clone *before* signing in to anything, or sign in again on the clone.

## Subscription login after installation

Provision the VM first, then transfer a private `.env` over SSH and run the separate
credential installer **as the same normal user**. This uses your existing Claude and
ChatGPT subscriptions. It does not configure separately billed API keys, browser
website sessions, or the other agents' accounts.

### 1. Prepare credentials on your laptop

Run once to get a Claude subscription token (browser approval required):

```bash
claude setup-token
```

For Codex, create a **separate ChatGPT login for each VM** using an isolated local
directory. This prevents multiple VMs from sharing and overwriting the same rotating
refresh-token cache. Complete the browser login on your laptop:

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

The format is also shown in [credentials.env.example](credentials.env.example).
Base64 is only an encoding; the whole `.env` is secret. The installer accepts plain
`KEY=value`, quoted values, or `export KEY=value` lines. It never sources or evaluates
the input. Both credentials are required; unrelated keys are rejected.

### 2. Transfer and install over SSH

Replace `youruser@agent-vm1` with your VM's reachable SSH user and hostname/IP.
If you used the original single-script download, first download the new installer
and its helper on the VM (or clone this repository there):

```bash
# On the VM, in the same directory as setup-agent-vm.sh:
mkdir -p scripts
curl -fsSLo setup-agent-auth.sh https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/setup-agent-auth.sh
curl -fsSLo scripts/setup_agent_auth.py https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/scripts/setup_agent_auth.py
chmod +x setup-agent-auth.sh
```

Then, from your laptop:

```bash
ssh youruser@agent-vm1 'umask 077; mkdir -p ~/.config/agent-vm; chmod 700 ~/.config/agent-vm; cat > ~/.config/agent-vm/credentials.env; chmod 600 ~/.config/agent-vm/credentials.env' < .env
ssh youruser@agent-vm1 'cd ~/agent-vm-setup && ./setup-agent-auth.sh ~/.config/agent-vm/credentials.env'
```

Adjust `~/agent-vm-setup` if you downloaded the scripts to another directory.
SSH must already be reachable and authenticated; the base installer installs/enables
OpenSSH and allows it through UFW. Tailscale enrollment, VM NAT forwarding, and any
cloud firewall rules still depend on where the VM runs.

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

After successful installation, remove the transfer copies of `.env` from the laptop
and VM if you no longer need them, or store them in your secrets manager. Take reusable
VM snapshots **before** credentials are installed; identity reset does not clear agent
credentials. Never commit `.env`, `auth.json`, or a token-bearing Claude settings file.

Official references: [Claude subscription tokens](https://code.claude.com/docs/en/authentication#generate-a-long-lived-token)
and [Codex authentication and headless login](https://learn.chatgpt.com/docs/auth).

## Other sign-ins

| Tool | How |
|---|---|
| Claude Code | Subscription credential installer above, or `claude auth login` |
| Codex | Subscription credential installer above, or `codex login --device-auth` |
| Antigravity | open over RDP → Google sign-in |
| Hermes | `hermes setup` / `hermes model`, then `/browser status` |
| gh | `gh auth login`, `gh auth setup-git` |
| Chrome | sign in to sites in the "Hermes Chrome" window (use a dedicated account) |
| Tailscale | `sudo tailscale up` |

> Docker-published ports bypass ufw — bind them to `127.0.0.1` unless you mean to expose them.

## Development checks

```bash
bash -n setup-agent-vm.sh setup-agent-auth.sh
python3 -m unittest discover -s tests -v
```

Tests use temporary homes and fake CLIs, never your real credentials or model APIs.
