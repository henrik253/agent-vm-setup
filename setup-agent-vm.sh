#!/usr/bin/env bash
# setup-agent-vm.sh — provision an Ubuntu 26.04 Desktop VM as an AI-agent workstation.
# It uses the desktop the VM already has; no second desktop, remote-desktop server or
# Docker is installed. Docker, XFCE, xrdp and Hermes Agent that an earlier version of
# this script installed are removed.
#
# Re-runnable: every step checks before acting, so running it again only fills gaps
# and refreshes packages.
#
# Usage (as your normal user, NOT root; it calls sudo itself):
#   ./setup-agent-vm.sh                 full setup, then the check
#   ./setup-agent-vm.sh --check         only print versions / service status
#   ./setup-agent-vm.sh --reset-identity NEW_HOSTNAME
#                                       run once on a CLONED VM: new hostname,
#                                       machine-id, SSH host keys
#   ./setup-agent-vm.sh --yes           skip the snapshot confirmation prompt
#   ./setup-agent-vm.sh --db-client     only install mongosh, the client for the shared
#                                       database on the host; changes nothing else. For
#                                       a VM that was set up before the database existed.
#   ./setup-agent-vm.sh --memory        only install or refresh the agents' memory: its tool, the
#                                       standing rules and the scheduled jobs; changes nothing else
#
# Tunables (environment variables):
#   SWAP_GB=6                 swap file size if the VM has < 4 GB swap (4–8 recommended)
#   INSTALL_TAILSCALE=0|1     install tailscale (you still run `sudo tailscale up` yourself)
#   NEW_HOSTNAME=agent-vm1    optionally set the hostname during setup
#   NVM_VERSION=v0.40.3       nvm release to install
#   CDP_PORT=9222             debugging port of Agent Chrome, the browser Claude Code and
#                             Codex control (localhost only)
#   MONGO_VERSION=9.0         release series of mongosh, the client for the shared
#                             database on the host (see setup-host-db.sh)
#   AGENT_JOBS="inbox-check"  domain jobs this VM runs besides the ones every VM runs (names from
#                             jobs/registry.json), kept for later runs; AGENT_JOBS="" runs only those

set -euo pipefail

SWAP_GB="${SWAP_GB:-6}"
INSTALL_TAILSCALE="${INSTALL_TAILSCALE:-0}"
NVM_VERSION="${NVM_VERSION:-v0.40.3}"
CDP_PORT="${CDP_PORT:-9222}"
MONGO_VERSION="${MONGO_VERSION:-9.0}"
FALLBACK_CODENAME="noble"
CHROME_PROFILE="$HOME/.agent-chrome"
OLD_CHROME_PROFILE="$HOME/.hermes-chrome"   # its name while Hermes used it
# Chrome DevTools MCP: the browser tool of Claude Code and Codex. Pinned, so that an
# update cannot change unnoticed what controls the signed-in browser. To update, set a
# newer version here (npm view chrome-devtools-mcp version) and run the script again.
CHROME_MCP_VERSION=1.17.0
LOG="$HOME/setup-agent-vm.log"
# The catalogs of the agents' extra tools and of the scheduled jobs; the monitor lists them.
REPO_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]-}")" && pwd)
TOOLS_REGISTRY="$REPO_DIR/tools/registry.json"
JOBS_REGISTRY="$REPO_DIR/jobs/registry.json"
JOBS_CONF="$HOME/.config/agent-jobs"
# Where the remote-control sessions of Claude Code and Codex start. Not $HOME: Claude
# Code's remote control does not accept the home folder as a trusted workspace.
WORKSPACE="$HOME/workspace"

FALLBACKS=()   # third-party repos that had to use the noble suite
WARNINGS=()
RELOGIN_NOTE="Log out/in (or reboot) once so new terminals pick up PATH (nvm, ~/.local/bin)."
REBOOT_NOTE="Reboot once: parts of the removed software stay active until then. New terminals then also pick up PATH (nvm, ~/.local/bin)."

c_bold=$'\e[1m'; c_green=$'\e[32m'; c_yellow=$'\e[33m'; c_red=$'\e[31m'; c_off=$'\e[0m'
step() { printf '\n%s==> %s%s\n' "$c_bold" "$*" "$c_off"; }
warn() { printf '%sWARN: %s%s\n' "$c_yellow" "$*" "$c_off"; WARNINGS+=("$*"); }
die()  { printf '%sERROR: %s%s\n' "$c_red" "$*" "$c_off" >&2; exit 1; }

# noninteractive: apt takes package defaults instead of stopping to ask. It is passed
# through `env` because Ubuntu 26.04's sudo (sudo-rs) ignores `sudo -E`.
APT=(sudo env DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

# --------------------------------------------------------------------------- helpers

load_user_path() {
  export PATH="$HOME/.local/bin:$PATH"
  export NVM_DIR="$HOME/.nvm"
  if [[ -s "$NVM_DIR/nvm.sh" ]]; then
    set +u; . "$NVM_DIR/nvm.sh"; set -u
  fi
}

# Download a signing key into /etc/apt/keyrings, de-armoring it if needed.
fetch_key() {
  local url=$1 dest=$2 tmp
  tmp=$(mktemp)
  curl -fsSL "$url" -o "$tmp"
  if grep -q 'BEGIN PGP' "$tmp"; then
    gpg --dearmor <"$tmp" | sudo tee "$dest" >/dev/null
  else
    sudo install -m 0644 "$tmp" "$dest"
  fi
  sudo chmod 0644 "$dest"
  rm -f "$tmp"
}

# Sets SUITE to this release's codename if the repo publishes it, else to noble.
# pick_suite NAME BASE [SUBPATH]; SUBPATH is for repos whose suites sit one level deeper.
pick_suite() {
  local name=$1 base=$2 sub=${3:-}
  if curl -fsIL "$base/dists/$CODENAME$sub/InRelease" >/dev/null 2>&1 \
     || curl -fsIL "$base/dists/$CODENAME$sub/Release" >/dev/null 2>&1; then
    SUITE=$CODENAME
  else
    SUITE=$FALLBACK_CODENAME
    FALLBACKS+=("$name ($base): no '$CODENAME' suite, using '$FALLBACK_CODENAME'")
  fi
}

# write_sources FILE URI SUITE COMPONENTS KEYRING [ARCH]
write_sources() {
  local file=$1 uri=$2 suite=$3 comps=$4 key=$5 arch=${6:-$ARCH}
  sudo tee "/etc/apt/sources.list.d/$file.sources" >/dev/null <<EOF
Types: deb
URIs: $uri
Suites: $suite
Components: $comps
Architectures: $arch
Signed-By: $key
EOF
}

ensure_line() {  # ensure_line FILE LINE  (sudo, idempotent)
  sudo grep -qxF -- "$2" "$1" 2>/dev/null || echo "$2" | sudo tee -a "$1" >/dev/null
}

chrome_bin() {
  command -v google-chrome-stable || command -v chromium || command -v chromium-browser || true
}

# --------------------------------------------------------------------------- check

run_check() {
  load_user_path
  local fmt='  %-20s %s\n'
  ver() {  # ver LABEL CMD...
    local label=$1; shift
    local out
    if out=$("$@" 2>/dev/null | head -n1) && [[ -n $out ]]; then
      printf "$fmt" "$label" "$out"
    else
      printf "$fmt" "$label" "${c_red}NOT FOUND${c_off}"
    fi
  }
  pkgver() { dpkg-query -W -f='${Version}' "$1" 2>/dev/null; }

  step "Installed tools"
  ver "Claude Code"   claude --version
  ver "Codex CLI"     codex --version
  ver "Antigravity"   pkgver antigravity
  if command -v google-chrome-stable >/dev/null; then
    ver "Google Chrome" google-chrome-stable --version
  else
    ver "Chromium"      chromium --version
  fi
  ver "Node.js"       node --version
  ver "npm"           npm --version
  ver "nvm"           bash -c '. "$HOME/.nvm/nvm.sh" && nvm --version'
  ver "uv"            uv --version
  ver "Python (uv)"   uv run --no-project python --version
  ver "gh"            gh --version
  ver "mongosh"       mongosh --version
  ver "git"           git --version
  ver "ripgrep"       rg --version
  ver "fd"            fdfind --version
  ver "jq"            jq --version
  ver "tmux"          tmux -V
  ver "htop"          htop --version
  ver "gnome-keyring" pkgver gnome-keyring
  if command -v tailscale >/dev/null; then ver "Tailscale" tailscale version; fi

  step "Services"
  svc() {
    local state; state=$(systemctl is-active "$1" 2>/dev/null || true)
    if [[ $state == active ]]; then printf "$fmt" "$1" "${c_green}running${c_off}"
    else printf "$fmt" "$1" "${c_red}${state:-missing}${c_off}"; fi
  }
  svc ssh
  svc unattended-upgrades
  if command -v tailscale >/dev/null; then svc tailscaled; fi
  if sudo ufw status | grep -q 'Status: active'; then
    printf "$fmt" "ufw" "${c_green}active${c_off}"
  else
    printf "$fmt" "ufw" "${c_red}inactive${c_off}"
  fi

  step "System"
  printf "$fmt" "hostname" "$(hostname)"
  printf "$fmt" "machine-id" "$(cat /etc/machine-id)"
  printf "$fmt" "swap" "$(free -h | awk '/^Swap:/{print $2" total, "$3" used"}')"
  printf "$fmt" "auto-upgrades" "$(apt-config dump APT::Periodic::Unattended-Upgrade | awk -F'"' '{print $2}')"
  if sudo test -e /etc/sudoers.d/agent-vm-bootstrap; then
    printf "$fmt" "sudo" "${c_yellow}works without a password while bootstrap.sh runs. If it is not running: sudo rm /etc/sudoers.d/agent-vm-bootstrap${c_off}"
  fi

  step "Agent Chrome (CDP on 127.0.0.1:$CDP_PORT)"
  local listen; listen=$(ss -Hltn "sport = :$CDP_PORT" | awk '{print $4}' | sort -u)
  if [[ -z $listen ]]; then
    printf "$fmt" "Chrome CDP" "not running (start 'Agent Chrome' from the app menu or run agent-chrome)"
  elif grep -qvE '^(127\.0\.0\.1|\[::1\]):' <<<"$listen"; then
    printf "$fmt" "Chrome CDP" "${c_red}EXPOSED on $listen — stop it!${c_off}"
  else
    printf "$fmt" "Chrome CDP" "${c_green}listening on $(echo $listen) (localhost only)${c_off}"
    curl -fs "http://127.0.0.1:$CDP_PORT/json/version" | jq -r '"  " + .Browser' 2>/dev/null || true
  fi
  if sudo ufw status | grep -q "$CDP_PORT.*DENY"; then printf "$fmt" "ufw $CDP_PORT" "explicitly denied"; fi

  step "Agent tools (tools/registry.json)"
  local name kind scope command
  while IFS=$'\t' read -r name kind scope command; do
    if [[ $kind == mcp && $scope == jobs ]]; then
      local open=()
      jq -e --arg n "$name" '.mcpServers[$n]' "$HOME/.claude.json" >/dev/null 2>&1 && open+=("Claude Code")
      grep -qs "^\[mcp_servers\.$name\]" "$HOME/.codex/config.toml" && open+=("Codex")
      if ((${#open[@]})); then
        printf "$fmt" "$name" "${c_red}also in the sessions of ${open[*]}; it is for jobs only (run this script again)${c_off}"
      elif [[ -x $HOME/.local/bin/$command ]]; then
        printf "$fmt" "$name" "${c_green}for scheduled jobs only${c_off}"
      else
        printf "$fmt" "$name" "${c_red}NOT FOUND ($command; run this script again)${c_off}"
      fi
    elif [[ $kind == mcp ]]; then
      local where=()
      jq -e --arg n "$name" '.mcpServers[$n]' "$HOME/.claude.json" >/dev/null 2>&1 && where+=("Claude Code")
      grep -qs "^\[mcp_servers\.$name\]" "$HOME/.codex/config.toml" && where+=("Codex")
      if ((${#where[@]} == 2)); then
        printf "$fmt" "$name" "${c_green}for Claude Code and Codex${c_off}"
      else
        printf "$fmt" "$name" "${c_red}NOT FOUND for $( ((${#where[@]})) && echo "one of them; only ${where[*]} has it" || echo "Claude Code and Codex") (run this script again)${c_off}"
      fi
    elif [[ -x $HOME/.local/bin/$command ]]; then
      printf "$fmt" "$name" "${c_green}command installed${c_off}"
    else
      printf "$fmt" "$name" "not installed yet (comes with its login from the host)"
    fi
  done < <(jq -r '.tools[] | [.name, .kind, .scope, .command] | @tsv' "$TOOLS_REGISTRY" 2>/dev/null)
  if [[ -x $HOME/.local/bin/agent-vault ]] && ! "$HOME/.local/bin/agent-vault" help </dev/null 2>/dev/null | grep -q "agent-vault find"; then
    printf "$fmt" "agent-vault" "${c_red}an old version (run ./setup-agent-vm.sh --memory)${c_off}"
  fi
  if jq -e '[.hooks.SessionStart[]?.hooks[]?.command // ""] | any(contains("agent-vault"))' "$HOME/.claude/settings.json" >/dev/null 2>&1; then
    printf "$fmt" "start page" "${c_green}shown when a Claude Code session starts${c_off}"
  else
    printf "$fmt" "start page" "not shown when a session starts (agent-vault start --install)"
  fi
  if [[ -s $HOME/.config/agent-mail/account.env ]]; then
    printf "$fmt" "mail account" "${c_green}installed${c_off}"
  else
    printf "$fmt" "mail account" "none yet (AGENT_MAIL_* in the .env for setup-agent-auth.sh)"
  fi

  step "Scheduled jobs (jobs/registry.json)"
  local jobs; jobs=$(enabled_jobs)
  [[ -n $jobs ]] || printf "$fmt" "jobs" "none in this VM (AGENT_JOBS=\"NAME ...\" ./setup-agent-vm.sh)"
  for name in $jobs; do
    if [[ ! -s $JOBS_CONF/$name.json ]]; then
      printf "$fmt" "$name" "${c_red}NOT FOUND ($JOBS_CONF/$name.json; run this script again)${c_off}"
    elif [[ $(systemctl --user is-active "agent-job-$name.timer" 2>/dev/null || true) == active ]]; then
      printf "$fmt" "$name" "${c_green}scheduled, next run $(systemctl --user show "agent-job-$name.timer" -p NextElapseUSecRealtime --value 2>/dev/null)${c_off}"
    else
      printf "$fmt" "$name" "${c_red}timer not active (systemctl --user status agent-job-$name.timer)${c_off}"
    fi
  done

  step "Remote control (connect from claude.ai/code, the Claude app, the Codex app)"
  local unit state
  for unit in claude codex; do
    state=$(systemctl --user is-active "agent-remote-$unit" 2>/dev/null || true)
    # Without a login Codex exits after a few seconds, and systemd tries again every 30
    # seconds: the state is then "active" or "activating", depending on the moment.
    if [[ $unit == codex && $state == activ* ]] && ! codex login status >/dev/null 2>&1; then
      printf "$fmt" "$unit" "waits for its sign-in (setup-agent-auth.sh), then connects by itself"
    elif [[ $state == active ]]; then
      printf "$fmt" "$unit" "${c_green}running, starts with the VM${c_off}"
    elif [[ $unit == claude ]] && ! claude_full_login; then
      printf "$fmt" "$unit" "waits for a full sign-in (claude auth login, then this script again)"
    elif [[ $unit == claude ]] && ! claude_remote_allowed; then
      printf "$fmt" "$unit" "waits for your yes (claude remote-control in ~/workspace, answer y)"
    else
      printf "$fmt" "$unit" "${c_red}${state:-not installed} (journalctl --user -u agent-remote-$unit)${c_off}"
    fi
  done

  step "Shared database (MongoDB on the host)"
  if [[ ! -s $HOME/.config/agent-vm/db.env || ! -x $HOME/.local/bin/agent-db ]]; then
    printf "$fmt" "agent-db" "no login yet (on the host: ./setup-host-db.sh --add-vm $(hostname))"
  elif [[ $(timeout 20 agent-db --eval 'db.runCommand({ping: 1}).ok' </dev/null 2>/dev/null) == 1 ]]; then
    printf "$fmt" "agent-db" "${c_green}signed in, the host answers${c_off}"
  else
    printf "$fmt" "agent-db" "${c_red}login installed, but the host's database does not answer${c_off}"
  fi

  step "Agent monitor (dashboard on the host)"
  if [[ ! -f $HOME/.config/systemd/user/agent-collector.service ]]; then
    printf "$fmt" "collector" "not installed (on the host: ./setup-host-monitor.sh --add-vm $(hostname))"
  elif [[ $(systemctl --user is-active agent-collector 2>/dev/null || true) == active ]]; then
    printf "$fmt" "collector" "${c_green}running, reports what the agents here do${c_off}"
  else
    printf "$fmt" "collector" "${c_red}installed, but not running (journalctl --user -u agent-collector)${c_off}"
  fi
}

# --------------------------------------------------------------------------- clone reset

reset_identity() {
  local new=${1:-}
  [[ -n $new ]] || die "usage: $0 --reset-identity NEW_HOSTNAME"
  step "Resetting machine identity for a cloned VM -> $new"

  sudo hostnamectl set-hostname "$new"
  if grep -q '^127\.0\.1\.1' /etc/hosts; then
    sudo sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$new/" /etc/hosts
  else
    echo -e "127.0.1.1\t$new" | sudo tee -a /etc/hosts >/dev/null
  fi

  # machine-id (also drives the DHCP client ID, so clones stop fighting over one IP)
  sudo rm -f /etc/machine-id /var/lib/dbus/machine-id
  sudo systemd-machine-id-setup
  sudo ln -sf /etc/machine-id /var/lib/dbus/machine-id

  # SSH host keys
  sudo rm -f /etc/ssh/ssh_host_*
  sudo ssh-keygen -A
  sudo systemctl restart ssh

  # Tailscale node identity must not be shared
  if sudo test -f /var/lib/tailscale/tailscaled.state; then
    sudo systemctl stop tailscaled
    sudo rm -f /var/lib/tailscale/tailscaled.state
    sudo systemctl start tailscaled
    echo "Tailscale state cleared: run 'sudo tailscale up' to register this VM as a new node."
  fi

  cat <<EOF

Done. Reboot now (sudo reboot) so DHCP, journald and D-Bus pick up the new identity.
From your client, remove the old host key:  ssh-keygen -R <old-ip-or-hostname>
If you cloned AFTER signing in to tools, both VMs now share those sessions/tokens
(~/.claude*, ~/.codex, ~/.config/gh, $CHROME_PROFILE, keyring).
Sign out and back in on this VM, or wipe those dirs, so each VM has its own credentials.
If the original used the shared database, give this VM its own login from the host:
  ./setup-host-db.sh --add-vm $new
EOF
}

# --------------------------------------------------------------------------- setup steps

preflight() {
  [[ $EUID -ne 0 ]] || die "run as your normal user (it uses sudo where needed), not as root"
  . /etc/os-release
  [[ ${ID:-} == ubuntu ]] || die "this script targets Ubuntu (found ${ID:-unknown})"
  CODENAME=$VERSION_CODENAME
  ARCH=$(dpkg --print-architecture)
  [[ $VERSION_ID == 26.04 ]] || warn "written for Ubuntu 26.04, this is $VERSION_ID ($CODENAME) — continuing"
  case $ARCH in amd64|arm64) ;; *) die "unsupported architecture $ARCH" ;; esac
  echo "Ubuntu $VERSION_ID ($CODENAME), $ARCH, user $USER"
  # Ask for the password once, unless sudo already works without one, as it does while
  # bootstrap.sh runs. There `sudo -v` would fail: it wants a terminal even then.
  sudo -n true 2>/dev/null || sudo -v
  # keep sudo alive for the run
  while true; do sudo -n true; sleep 50; kill -0 "$$" 2>/dev/null || exit; done 2>/dev/null &
}

snapshot_reminder() {
  cat <<EOF

${c_yellow}${c_bold}SNAPSHOT REMINDER${c_off}
Take a VM snapshot NOW (before setup) so you can roll back.
Take another one after the script finishes and the check looks good.
EOF
  if [[ ${ASSUME_YES:-0} != 1 && -t 0 ]]; then
    read -r -p "Snapshot taken? Press Enter to continue, Ctrl-C to abort. " _
  fi
}

set_hostname() {
  [[ -n ${NEW_HOSTNAME:-} && $(hostname) != "$NEW_HOSTNAME" ]] || return 0
  step "Setting hostname to $NEW_HOSTNAME"
  sudo hostnamectl set-hostname "$NEW_HOSTNAME"
  sudo sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$NEW_HOSTNAME/" /etc/hosts
}

# Earlier versions of this script installed Docker; it is no longer part of the setup.
# This undoes exactly that install. The marker is the apt source that version wrote, so
# a Docker set up any other way is left alone.
remove_old_docker() {
  local src=/etc/apt/sources.list.d/docker.sources key=/etc/apt/keyrings/docker.gpg
  grep -qs "^Signed-By: $key\$" "$src" || return 0
  step "Removing Docker (installed by an earlier version of this script)"

  # Ask the daemon what it holds while it still runs: its data is deleted only if empty.
  local held
  held=$(sudo sh -c 'docker ps -aq && docker images -q && docker volume ls -q' 2>/dev/null) || held=unknown

  local pkgs=() p
  for p in docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin \
           docker-ce-rootless-extras docker-model-plugin; do
    if dpkg -s "$p" >/dev/null 2>&1; then pkgs+=("$p"); fi
  done
  if ((${#pkgs[@]})); then "${APT[@]}" purge "${pkgs[@]}"; fi
  sudo rm -f "$src" "$key"
  if id -nG "$USER" | grep -qw docker; then sudo gpasswd -d "$USER" docker >/dev/null; fi

  if [[ -z $held ]]; then
    sudo rm -rf /var/lib/docker /var/lib/containerd
  else
    warn "Docker's data was kept: it holds containers, images or volumes, or could not be checked. To delete it: sudo rm -rf /var/lib/docker /var/lib/containerd"
  fi
  RELOGIN_NOTE=$REBOOT_NOTE   # Docker's network bridge and firewall rules stay until then
}

is_installed() { [[ $(dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null) == installed ]]; }

# Make GDM the login screen. systemd starts whatever the link points at, and gdm3's
# package scripts rebuild the link from the file on every upgrade, so both are set.
use_gdm() {
  local unit=/lib/systemd/system/gdm3.service link=/etc/systemd/system/display-manager.service
  [[ -e $unit ]] || return 0
  # Leave a working choice alone; only replace lightdm or a link that points nowhere.
  if [[ -e $link && $(readlink -f "$link") != */lightdm.service ]]; then return 0; fi
  echo /usr/sbin/gdm3 | sudo tee /etc/X11/default-display-manager >/dev/null
  sudo ln -sf "$unit" "$link"
}

# Earlier versions of this script added an XFCE desktop and xrdp next to the VM's own
# desktop. This removes them again. The marker is the polkit rule that version wrote;
# it is deleted last, so an interrupted removal is picked up by the next run.
remove_old_desktop() {
  local rule=/etc/polkit-1/rules.d/45-xrdp-colord.rules
  sudo test -e "$rule" || return 0
  step "Removing XFCE and xrdp (installed by an earlier version of this script)"

  local pkgs=() p
  for p in xubuntu-core xubuntu-desktop-minimal xrdp xorgxrdp; do
    if dpkg -s "$p" >/dev/null 2>&1; then pkgs+=("$p"); fi
  done
  if ((${#pkgs[@]})); then
    if [[ -n ${XRDP_SESSION:-} || ${XDG_CURRENT_DESKTOP:-} == *XFCE* ]]; then
      warn "XFCE and xrdp were not removed: this run was started inside the XFCE or xrdp session that the removal would break. Run the script again over SSH or from the VM's GNOME desktop."
      return 0
    fi
    # Dry run first: go ahead only if GNOME is installed and the removal leaves it alone.
    local plan
    if ! is_installed gdm3 || ! plan=$("${APT[@]}" -s purge --autoremove "${pkgs[@]}") \
       || grep -qE '^(Remv|Purg) (gdm3|gnome-shell|ubuntu-session) ' <<<"$plan"; then
      warn "XFCE and xrdp were left installed: apt's dry run failed, or the removal would leave this VM without a GNOME desktop."
      return 0
    fi
    # Removing lightdm stops it, which would end the desktop session it is running.
    if systemctl is-active --quiet lightdm; then
      use_gdm
      RELOGIN_NOTE=$REBOOT_NOTE
      warn "XFCE and xrdp were not removed yet: the XFCE login screen (lightdm) is running, and removing it would end the desktop session. GDM is the login screen from the next boot. Reboot, then run this script again."
      return 0
    fi
    # --autoremove also takes what was installed only for them (and anything else apt
    # already considered unused).
    "${APT[@]}" purge --autoremove "${pkgs[@]}"
  fi
  use_gdm   # lightdm's removal leaves the display-manager link pointing at nothing

  # Files the earlier version wrote. Anything you added to them is kept.
  if [[ $(cat "$HOME/.xsession" 2>/dev/null) == startxfce4 ]]; then rm -f "$HOME/.xsession"; fi
  if [[ -f $HOME/.xsessionrc ]]; then
    sed -i -E '/^export XDG_(SESSION_DESKTOP=xubuntu|CURRENT_DESKTOP=XFCE|DATA_DIRS=.*xfce4.*|CONFIG_DIRS=.*xdg-xubuntu.*)$/d' "$HOME/.xsessionrc"
    if [[ ! -s $HOME/.xsessionrc ]]; then rm -f "$HOME/.xsessionrc"; fi
  fi
  sudo rm -f "$rule"
  RELOGIN_NOTE=$REBOOT_NOTE
}

base_packages() {
  step "Base packages"
  "${APT[@]}" update
  "${APT[@]}" upgrade
  "${APT[@]}" install \
    git curl wget ca-certificates gnupg build-essential unzip xdg-utils python3 \
    ripgrep fd-find jq tmux htop openssh-server \
    fonts-noto-color-emoji gnome-keyring libsecret-1-0 \
    software-properties-common libatomic1 \
    unattended-upgrades ufw
  mkdir -p "$HOME/.local/bin"
  ln -sf "$(command -v fdfind)" "$HOME/.local/bin/fd"
  sudo install -d -m 0755 /etc/apt/keyrings
  sudo systemctl enable --now ssh
}

setup_swap() {
  step "Swap"
  local have_mb; have_mb=$(free -m | awk '/^Swap:/{print $2}')
  # 3900, not 4096: a 4 GiB swap file reports as 4095 MB
  if (( have_mb >= 3900 )); then
    echo "Already ${have_mb} MB swap, leaving it alone."
    return
  fi
  if [[ ! -f /swapfile ]]; then
    sudo fallocate -l "${SWAP_GB}G" /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=$((SWAP_GB*1024))
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
  fi
  swapon --show=NAME --noheadings | grep -qx /swapfile || sudo swapon /swapfile
  ensure_line /etc/fstab '/swapfile none swap sw 0 0'
  echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swappiness.conf >/dev/null
  sudo sysctl -q --system
}

setup_unattended_upgrades() {
  step "Unattended security upgrades"
  sudo tee /etc/apt/apt.conf.d/20auto-upgrades >/dev/null <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Download-Upgradeable-Packages "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
  sudo systemctl enable --now unattended-upgrades
}

setup_chrome() {
  step "Browser"
  if [[ $ARCH == amd64 ]]; then
    if dpkg -s google-chrome-stable >/dev/null 2>&1; then
      echo "Google Chrome already installed (updates come via its own apt repo)."
    else
      local d; d=$(mktemp -d); chmod 755 "$d"
      curl -fsSL -o "$d/chrome.deb" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
      "${APT[@]}" install "$d/chrome.deb"   # postinst adds Google's 'stable' apt repo
      rm -rf "$d"
    fi
  else
    # ARM: Google ships no Linux arm64 Chrome; Ubuntu's chromium is a snap.
    # xtradeb/apps PPA provides a real chromium .deb.
    if ! compgen -G "/etc/apt/sources.list.d/xtradeb-*" >/dev/null; then
      sudo add-apt-repository -y -n ppa:xtradeb/apps || true
    fi
    pick_suite "xtradeb/apps PPA (chromium)" "https://ppa.launchpadcontent.net/xtradeb/apps/ubuntu"
    sudo sed -i "s/^Suites: .*/Suites: $SUITE/" /etc/apt/sources.list.d/xtradeb-*.sources
    sudo tee /etc/apt/preferences.d/xtradeb-chromium >/dev/null <<'EOF'
Package: chromium*
Pin: release o=LP-PPA-xtradeb-apps
Pin-Priority: 1001
EOF
    "${APT[@]}" update
    "${APT[@]}" install chromium
  fi
}

setup_antigravity() {
  step "Google Antigravity"
  # Suite is 'antigravity-debian' (release-independent), so no noble fallback needed.
  fetch_key https://us-central1-apt.pkg.dev/doc/repo-signing-key.gpg /etc/apt/keyrings/antigravity-repo-key.gpg
  write_sources antigravity https://us-central1-apt.pkg.dev/projects/antigravity-auto-updater-dev/ \
    antigravity-debian main /etc/apt/keyrings/antigravity-repo-key.gpg
  "${APT[@]}" update
  "${APT[@]}" install antigravity || warn "Antigravity package failed to install on $ARCH — see output above"
}

setup_gh() {
  step "GitHub CLI"
  fetch_key https://cli.github.com/packages/githubcli-archive-keyring.gpg /etc/apt/keyrings/githubcli-archive-keyring.gpg
  write_sources github-cli https://cli.github.com/packages stable main /etc/apt/keyrings/githubcli-archive-keyring.gpg
  "${APT[@]}" update
  "${APT[@]}" install gh
}

setup_mongosh() {
  step "MongoDB shell (client for the shared database on the host)"
  local base=https://repo.mongodb.org/apt/ubuntu major=${MONGO_VERSION%%.*} key
  key=/etc/apt/keyrings/mongodb-server-$major.gpg
  pick_suite "MongoDB" "$base" "/mongodb-org/$MONGO_VERSION"
  fetch_key "https://pgp.mongodb.com/server-$major.asc" "$key"
  write_sources mongodb-org "$base" "$SUITE/mongodb-org/$MONGO_VERSION" multiverse "$key"
  "${APT[@]}" update
  "${APT[@]}" install mongodb-mongosh
}

setup_tailscale() {
  [[ $INSTALL_TAILSCALE == 1 ]] || return 0
  step "Tailscale"
  pick_suite "Tailscale" https://pkgs.tailscale.com/stable/ubuntu
  fetch_key "https://pkgs.tailscale.com/stable/ubuntu/$SUITE.noarmor.gpg" /etc/apt/keyrings/tailscale-archive-keyring.gpg
  write_sources tailscale https://pkgs.tailscale.com/stable/ubuntu "$SUITE" main /etc/apt/keyrings/tailscale-archive-keyring.gpg
  "${APT[@]}" update
  "${APT[@]}" install tailscale
  sudo systemctl enable --now tailscaled
}

setup_node() {
  step "Node.js LTS via nvm $NVM_VERSION"
  export NVM_DIR="$HOME/.nvm"
  if [[ ! -s $NVM_DIR/nvm.sh ]]; then
    curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/$NVM_VERSION/install.sh" | PROFILE="$HOME/.bashrc" bash
  fi
  set +u
  . "$NVM_DIR/nvm.sh"
  nvm install --lts --latest-npm
  nvm alias default 'lts/*'
  nvm use default >/dev/null
  set -u
}

setup_uv() {
  step "Python via uv"
  if command -v uv >/dev/null || [[ -x $HOME/.local/bin/uv ]]; then
    "$HOME/.local/bin/uv" self update || true
  else
    curl -LsSf https://astral.sh/uv/install.sh | sh
  fi
  load_user_path
  uv python install
}

setup_claude() {
  step "Claude Code"
  load_user_path
  if command -v claude >/dev/null; then
    echo "Already installed (native install auto-updates)."
  else
    curl -fsSL https://claude.ai/install.sh | bash
  fi
}

setup_codex() {
  step "OpenAI Codex CLI"
  load_user_path
  npm i -g @openai/codex   # global into the nvm node, no sudo
}

# Earlier versions of this script installed Hermes Agent and a Chrome for it. Hermes is
# no longer part of the setup; its Chrome stays as Agent Chrome, now for Claude Code and
# Codex. The marker is the old browser launcher, which only this script wrote. It is
# deleted last, so an interrupted removal is picked up by the next run.
remove_old_hermes() {
  local marker="$HOME/.local/bin/hermes-chrome"
  [[ -e $marker ]] || return 0
  step "Removing Hermes Agent (installed by an earlier version of this script)"

  # The browser profile keeps its sign-ins under its new name. Moving it under a
  # running Chrome would break that Chrome, so that waits for the next run.
  if [[ -d $OLD_CHROME_PROFILE && ! -e $CHROME_PROFILE ]]; then
    if pgrep -u "$USER" -f -- "--user-data-dir=$OLD_CHROME_PROFILE" >/dev/null; then
      warn "Hermes Chrome is still open, so its profile was not renamed yet. Close it, then run this script again."
      return 0
    fi
    mv "$OLD_CHROME_PROFILE" "$CHROME_PROFILE"
    echo "The browser profile is now $CHROME_PROFILE, with its sign-ins."
  elif [[ -d $OLD_CHROME_PROFILE ]]; then
    warn "$OLD_CHROME_PROFILE was kept: $CHROME_PROFILE exists too. Agent Chrome uses the latter. Delete the old one when you no longer need its sign-ins."
  fi

  # Hermes' own uninstaller: its program, launcher and gateway service. It keeps
  # Hermes' data in ~/.hermes (sessions, memories, settings).
  local hermes="$HOME/.hermes/hermes-agent/.hermes/bin/hermes"
  if [[ -d $HOME/.hermes/hermes-agent ]]; then
    if [[ ! -x $hermes ]] || ! "$hermes" uninstall --yes </dev/null; then
      warn "Hermes Agent could not be removed (see the output above). Run 'hermes uninstall', then this script again."
      return 0
    fi
    warn "Hermes' data was kept in ~/.hermes (sessions, memories, its own logins). To delete it: rm -rf ~/.hermes"
  fi

  rm -f "$HOME/.local/share/applications/hermes-chrome.desktop" "$HOME/.config/autostart/hermes-chrome.desktop"
  rm -f "$marker"
}

setup_agent_chrome() {
  step "Agent Chrome: the browser Claude Code and Codex control (CDP on 127.0.0.1:$CDP_PORT)"
  local bin; bin=$(chrome_bin)
  [[ -n $bin ]] || { warn "no Chrome/Chromium found, skipping Agent Chrome"; return; }
  mkdir -p "$CHROME_PROFILE" "$HOME/.local/bin" "$HOME/.local/share/applications"
  chmod 700 "$CHROME_PROFILE"

  cat >"$HOME/.local/bin/agent-chrome" <<EOF
#!/usr/bin/env bash
# Chrome for the agents: separate profile, CDP on localhost only.
# Chrome binds the debug port to 127.0.0.1 by default; we never pass
# --remote-debugging-address, and ufw denies $CDP_PORT as a second layer.
if curl -fs http://127.0.0.1:$CDP_PORT/json/version >/dev/null 2>&1; then
  echo "Agent Chrome already running on 127.0.0.1:$CDP_PORT"; exit 0
fi
exec "$bin" \\
  --user-data-dir="$CHROME_PROFILE" \\
  --remote-debugging-port=$CDP_PORT \\
  --password-store=gnome-libsecret \\
  --no-first-run --no-default-browser-check \\
  "\$@"
EOF
  chmod +x "$HOME/.local/bin/agent-chrome"

  # Started on demand from the app menu, so an idle Chrome doesn't hold RAM after login.
  local desktop="[Desktop Entry]
Type=Application
Name=Agent Chrome
Comment=Chrome profile that Claude Code and Codex control (CDP 127.0.0.1:$CDP_PORT)
Exec=$HOME/.local/bin/agent-chrome
Icon=$( [[ $bin == *google-chrome* ]] && echo google-chrome || echo chromium )
Terminal=false
Categories=Network;WebBrowser;"
  echo "$desktop" >"$HOME/.local/share/applications/agent-chrome.desktop"
}

# Chrome DevTools MCP, attached to Agent Chrome, as a tool of Claude Code and Codex. Both
# start it through one launcher, so the version and the port are set in one place.
setup_browser_tool() {
  step "Browser tool for Claude Code and Codex (Chrome DevTools MCP $CHROME_MCP_VERSION)"
  load_user_path
  local tool="$HOME/.local/bin/agent-browser-mcp"
  cat >"$tool" <<EOF
#!/usr/bin/env bash
# Chrome DevTools MCP $CHROME_MCP_VERSION for Claude Code and Codex, attached to Agent Chrome on
# 127.0.0.1:$CDP_PORT. Written by setup-agent-vm.sh, which pins the version.
# It sends Google no usage statistics and no visited addresses (CrUX lookups).
# MCP speaks over stdout, so nothing else may print there.
export NVM_DIR="\$HOME/.nvm"
. "\$NVM_DIR/nvm.sh" >/dev/null 2>&1
export CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS=1
exec npx -y chrome-devtools-mcp@$CHROME_MCP_VERSION --browserUrl http://127.0.0.1:$CDP_PORT \\
  --no-usage-statistics --no-performance-crux "\$@"
EOF
  chmod +x "$tool"
  # Download it now, so the agents' first use does not wait for it.
  npx -y "chrome-devtools-mcp@$CHROME_MCP_VERSION" --version >/dev/null \
    || warn "Chrome DevTools MCP $CHROME_MCP_VERSION could not be downloaded; the agents fetch it on first use"

  register_tool chrome-devtools "$tool"
}

# register_tool NAME LAUNCHER: an MCP tool for Claude Code and Codex. Registered again on
# every run, so a changed launcher takes effect. Only tools in tools/registry.json.
register_tool() {
  local name=$1 launcher=$2
  jq -e --arg n "$name" '.tools[] | select(.name == $n and .kind == "mcp" and .scope == "agents")' "$TOOLS_REGISTRY" >/dev/null \
    || die "$name is not an MCP tool for the agents in tools/registry.json; add it there first"
  claude mcp remove --scope user "$name" >/dev/null 2>&1 || true
  claude mcp add --scope user "$name" -- "$launcher" >/dev/null \
    || warn "Claude Code: the tool $name could not be added (claude mcp add --scope user $name -- $launcher)"
  codex mcp remove "$name" >/dev/null 2>&1 || true
  codex mcp add "$name" -- "$launcher" >/dev/null \
    || warn "Codex: the tool $name could not be added (codex mcp add $name -- $launcher)"
}

# unregister_tool NAME: take a jobs-only tool out of Claude Code's and Codex's sessions,
# where an earlier version of this script put it.
unregister_tool() {
  local name=$1
  if jq -e --arg n "$name" '.mcpServers[$n]' "$HOME/.claude.json" >/dev/null 2>&1; then
    claude mcp remove --scope user "$name" >/dev/null && echo "Removed $name from Claude Code's sessions (it is for jobs only)."
  fi
  if grep -qs "^\[mcp_servers\.$name\]" "$HOME/.codex/config.toml"; then
    codex mcp remove "$name" >/dev/null && echo "Removed $name from Codex's sessions (it is for jobs only)."
  fi
}

# agent-mail: read-only access to the agents' mailbox, for scheduled jobs only, so that
# exactly one job reads the mail and no Claude Code or Codex session can. Standard
# library only, so it runs on the system Python. The account comes with setup-agent-auth.sh.
setup_mail_tool() {
  step "Mail tool for scheduled jobs (agent-mail, read-only)"
  load_user_path
  local lib="$HOME/.local/lib/agent-tools" tool="$HOME/.local/bin/agent-mail-mcp"
  install -d -m 0755 "$lib" "$HOME/.local/bin"
  install -m 0644 "$REPO_DIR/tools/agent-mail/agent_mail.py" "$lib/agent_mail.py"
  cat >"$tool" <<EOF
#!/usr/bin/env bash
# agent-mail: read-only access to the agents' mailbox, started by scheduled jobs only.
# Written by setup-agent-vm.sh from tools/agent-mail/agent_mail.py.
exec /usr/bin/python3 -I "$lib/agent_mail.py" "\$@"
EOF
  chmod +x "$tool"
  unregister_tool agent-mail
}

# agent-vault: this VM's own memory (~/vault, an Obsidian vault) and the shared one of all VMs, for
# Claude Code, Codex and the vault-tidy job. The vault itself comes from the host:
# scripts/enroll-vm-vault.sh.
setup_vault_tool() {
  step "Memory tool for Claude Code and Codex (agent-vault)"
  load_user_path
  install_vault_tool
  register_tool agent-vault "$HOME/.local/bin/agent-vault-mcp"
}

# The files and commands of the memory tool, and what the agents are told about it and about the
# shared database. setup_jobs calls this too, because a tested release runs only setup_jobs on an
# enrolled VM (scripts/update_vm.py): so a release brings all of the memory, and not half of it.
# Standard library only, so it runs on the system Python.
install_vault_tool() {
  local lib="$HOME/.local/lib/agent-tools" bin="$HOME/.local/bin" part
  install -d -m 0755 "$lib" "$bin"
  for part in agent_vault vault_start vault_changes vault_said vault_cost vault_tidy; do
    install -m 0644 "$REPO_DIR/tools/agent-vault/$part.py" "$lib/$part.py"
  done
  cat >"$bin/agent-vault-mcp" <<EOF
#!/usr/bin/env bash
# agent-vault: the memory of this VM's agents, for Claude Code, Codex and scheduled jobs (MCP).
# Written by setup-agent-vm.sh from tools/agent-vault/agent_vault.py.
exec /usr/bin/python3 -I "$lib/agent_vault.py" "\$@"
EOF
  # The same tools in the shell, for helper agents and scripts, and what belongs to a session's
  # start: what the person changed in the notes, and what was said in the chats.
  cat >"$bin/agent-vault" <<EOF
#!/usr/bin/env bash
# agent-vault: the memory of this VM's agents in the shell (agent-vault help).
# Written by setup-agent-vm.sh from tools/agent-vault/agent_vault.py.
[[ \$# -gt 0 ]] || set -- help
# When a release is taken back, the files beside this one are older than it, and would answer nothing at all.
[[ -f "$lib/vault_start.py" ]] || { echo "agent-vault: the memory tool here is older than this command. In agent-vm-setup: ./setup-agent-vm.sh --memory" >&2; exit 1; }
exec /usr/bin/python3 -I "$lib/agent_vault.py" "\$@"
EOF
  cat >"$bin/agent-vault-cost" <<EOF
#!/usr/bin/env bash
# agent-vault-cost: what looking things up in ~/vault and ~/shared-vault costs, and the waste.
# Written by setup-agent-vm.sh from tools/agent-vault/vault_cost.py.
exec /usr/bin/python3 -I "$lib/vault_cost.py" "\$@"
EOF
  chmod +x "$bin/agent-vault-mcp" "$bin/agent-vault" "$bin/agent-vault-cost"
  # The agents' standing rules and Claude Code's start page, in a VM that has its vault already.
  if [[ -d $HOME/vault/.git ]]; then bash "$REPO_DIR/scripts/enroll-vm-vault.sh" --rules; fi
  if [[ -s $HOME/.config/agent-vm/db.env ]]; then bash "$REPO_DIR/scripts/enroll-vm-db.sh" --rules; fi
}

# agent-db-backup: the shared database in a private GitHub repo. Every VM has the command, for a
# restore; the one VM that chooses the job db-backup makes the backups.
install_backup_tool() {
  local lib="$HOME/.local/lib/agent-tools/agent-db-backup" tool="$HOME/.local/bin/agent-db-backup"
  install -d -m 0755 "$lib" "$HOME/.local/bin"
  install -m 0644 "$REPO_DIR/tools/agent-db-backup/dump.js" "$REPO_DIR/tools/agent-db-backup/restore.js" "$lib/"
  install -m 0755 "$REPO_DIR/tools/agent-db-backup/agent_db_backup.sh" "$lib/"
  cat >"$tool" <<EOF
#!/usr/bin/env bash
# agent-db-backup: the shared database in a private GitHub repo, and the way back (--help).
# Written by setup-agent-vm.sh from tools/agent-db-backup/.
exec "$lib/agent_db_backup.sh" "\$@"
EOF
  chmod +x "$tool"
}

# The jobs this VM chose: AGENT_JOBS if set (and then remembered), else what was remembered.
chosen_jobs() {
  if [[ -n ${AGENT_JOBS+set} ]]; then
    tr ', ' '\n\n' <<<"$AGENT_JOBS" | sed '/^$/d' | sort -u | tr '\n' ' '
  else
    cat "$JOBS_CONF/enabled" 2>/dev/null || true
  fi
}

# The jobs this VM runs: the ones every VM runs (everywhere: true), and the ones it chose.
enabled_jobs() {
  { tr ' ' '\n' <<<"$(chosen_jobs)"; jq -r '.jobs[] | select(.everywhere == true) | .name' "$JOBS_REGISTRY"; } \
    | sed '/^$/d' | sort -u | tr '\n' ' '
}

# Scheduled agent runs: a systemd user timer per job, which starts `agent-job NAME`. The
# runner gives the agent only the job's tools from tools/registry.json; each run is an
# ordinary session in ~/agent-jobs/NAME, so the monitor shows it like any other.
setup_jobs() {
  step "Scheduled jobs (jobs/registry.json)"
  local units="$HOME/.config/systemd/user" jobs name chosen
  chosen=$(chosen_jobs)
  jobs=$(enabled_jobs)
  install -d -m 0700 "$JOBS_CONF"
  install -d -m 0755 "$units" "$HOME/agent-jobs"
  for name in $jobs; do
    jq -e --arg n "$name" '.jobs[] | select(.name == $n)' "$JOBS_REGISTRY" >/dev/null \
      || die "AGENT_JOBS: there is no job '$name' in jobs/registry.json"
  done
  install_vault_tool
  install_backup_tool

  # Beside the old one first: a job can be running, and its shell still reads that file.
  cat >"$HOME/.local/bin/agent-job.new" <<'EOF'
#!/usr/bin/env bash
# agent-job NAME: one run of a scheduled job, as its systemd timer starts it.
# Written by setup-agent-vm.sh; the job comes from ~/.config/agent-jobs/NAME.json.
set -euo pipefail
name=${1:?usage: agent-job NAME}
gate="$HOME/.local/state/agent-updates"
if [[ -f "$gate/enrolled" ]]; then
  exec 9>>"$gate/jobs.lock"
  flock -s 9
  python3 "$gate/update_gate.py" job || exit 0
fi
[[ $name =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo "agent-job: invalid job name" >&2; exit 2; }
job="$HOME/.config/agent-jobs/$name.json"
[[ -f $job ]] || { echo "agent-job: no job $name here (setup-agent-vm.sh installs jobs)" >&2; exit 2; }
export PATH="$HOME/.local/bin:$PATH"
export NVM_DIR="$HOME/.nvm"
. "$NVM_DIR/nvm.sh" >/dev/null 2>&1 || true
work="$HOME/agent-jobs/$name"
mkdir -p "$work"
cd "$work"
exec 8>.lock
flock -n 8 || { echo "agent-job: $name is running already."; exit 0; }
# A job can name a program that looks for work first (first), so that no agent starts when there is none: it ends with 3
# then. What it prints is the agent's list of work and stands after the prompt. If it breaks, the job fails, and the
# monitor shows it. A job without a prompt is that program alone. The program in after has the last word: it gets the
# agent's answer as JSON, checks what the agent did, and its exit code is the job's.
first=$(jq -r '.first // empty' "$job")
prompt=$(jq -r '.prompt // empty' "$job")
after=$(jq -r '.after // empty' "$job")
found=""
if [[ -n $first ]]; then
  read -ra words <<<"$first"
  code=0
  found=$("${words[@]}") || code=$?
  if [[ $code == 3 ]]; then
    echo "agent-job: $name has nothing to do ($first): no agent started."
    exit 0
  fi
  [[ -n $prompt && $code == 0 ]] || { echo "$found"; exit "$code"; }
  [[ -n $found ]] || { echo "agent-job: '$first' printed no work, so no agent started." >&2; exit 1; }
  found=$(printf '\n\nWhat "%s" found just now:\n\n%s' "$first" "$found")
fi
[[ $(jq -r .agent "$job") == claude-code ]] || { echo "agent-job: only claude-code jobs can run yet" >&2; exit 2; }
# Only the job's tools: its MCP servers and nothing else (of a server named in calls only those tools), its commands
# through Bash and no other command, no other built-in tool. Anything else is refused, not asked about. Commits a
# server makes carry the job's name. max_units ends a run that costs more, in dollars at list price, and timeout one
# that takes too long, three minutes before systemd ends the job: the program in after has to check it all the same.
# (--foreground: a run started by hand ends with Ctrl-C or when its window is closed.)
mcp=$(jq -c --arg n "$name" '{mcpServers: (.mcp | with_entries(.value = {type: "stdio", command: .value, env: {GIT_AUTHOR_NAME: $n}}))}' "$job")
allowed=$(jq -r '. as $job | [(.mcp | keys[] as $t | "mcp__" + $t + ($job.calls[$t] | if . then "__" + .[] else "" end)),
  (.commands[] | "Bash(" + . + " *)")] | join(",")' "$job")
builtin=$(jq -r 'if (.commands | length) > 0 then "Bash" else "" end' "$job")
run=(timeout --foreground -k 20 "$(jq -r '[(.timeout_minutes // 15) * 60 - 180, 60] | max' "$job")" claude -p --strict-mcp-config --mcp-config "$mcp" --tools "$builtin" --allowedTools "$allowed" --permission-mode dontAsk
  --max-budget-usd "$(jq -r '.max_units // 5' "$job")" --output-format)
if [[ -n $after ]]; then
  read -ra words <<<"$after"
  printf '%s%s\n' "$prompt" "$found" | "${run[@]}" json | "${words[@]}"
else
  printf '%s%s\n' "$prompt" "$found" | exec "${run[@]}" text
fi
EOF
  chmod 755 "$HOME/.local/bin/agent-job.new"
  mv "$HOME/.local/bin/agent-job.new" "$HOME/.local/bin/agent-job"

  # Remove the jobs this VM no longer runs.
  local unit old
  for unit in "$units"/agent-job-*.timer; do
    [[ -e $unit ]] || continue
    old=$(basename "$unit" .timer); old=${old#agent-job-}
    if [[ " $jobs " != *" $old "* ]]; then
      systemctl --user disable --now "agent-job-$old.timer" >/dev/null 2>&1 || true
      rm -f "$units/agent-job-$old.timer" "$units/agent-job-$old.service" "$JOBS_CONF/$old.json"
      echo "Removed the job $old."
    fi
  done

  local title schedule timeout tool kind launcher program
  for name in $jobs; do
    schedule=$(jq -r --arg n "$name" '.jobs[] | select(.name == $n) | .schedule' "$JOBS_REGISTRY")
    systemd-analyze calendar "$schedule" >/dev/null 2>&1 || die "job $name: '$schedule' is not a systemd calendar time"
    for program in $(jq -r --arg n "$name" '.jobs[] | select(.name == $n) | (.first, .after) // empty | split(" ")[0]' "$JOBS_REGISTRY"); do
      jq -e --arg c "$program" '.tools[] | select(.kind == "command" and .command == $c)' "$TOOLS_REGISTRY" >/dev/null \
        || die "job $name runs '$program' before or after its agent, but that is no command in tools/registry.json"
    done
    # The job as the runner reads it, with each tool resolved to how it is started here.
    local mcp='{}' commands='[]'
    for tool in $(jq -r --arg n "$name" '.jobs[] | select(.name == $n) | .tools[]' "$JOBS_REGISTRY"); do
      kind=$(jq -r --arg t "$tool" '.tools[] | select(.name == $t) | .kind' "$TOOLS_REGISTRY")
      case $kind in
        mcp)
          launcher="$HOME/.local/bin/$(jq -r --arg t "$tool" '.tools[] | select(.name == $t) | .command' "$TOOLS_REGISTRY")"
          [[ -x $launcher ]] || die "job $name needs the tool $tool, which is not installed ($launcher)"
          mcp=$(jq -c --arg t "$tool" --arg l "$launcher" '. + {($t): $l}' <<<"$mcp") ;;
        command) commands=$(jq -c --arg c "$(jq -r --arg t "$tool" '.tools[] | select(.name == $t) | .command' "$TOOLS_REGISTRY")" '. + [$c]' <<<"$commands") ;;
        *) die "job $name: the tool $tool is not in tools/registry.json" ;;
      esac
    done
    jq --arg n "$name" --argjson mcp "$mcp" --argjson commands "$commands" \
      '.jobs[] | select(.name == $n) | . + {mcp: $mcp, commands: $commands}' "$JOBS_REGISTRY" >"$JOBS_CONF/$name.json"
    chmod 600 "$JOBS_CONF/$name.json"
    title=$(jq -r --arg n "$name" '.jobs[] | select(.name == $n) | .title' "$JOBS_REGISTRY")
    timeout=$(jq -r --arg n "$name" '.jobs[] | select(.name == $n) | .timeout_minutes // 15' "$JOBS_REGISTRY")
    cat >"$units/agent-job-$name.service" <<EOF
[Unit]
Description=Agent job $name: $title
After=network-online.target

[Service]
Type=oneshot
ExecStart=%h/.local/bin/agent-job $name
TimeoutStartSec=${timeout}min
UMask=0077
EOF
    cat >"$units/agent-job-$name.timer" <<EOF
[Unit]
Description=Schedule of agent job $name

[Timer]
OnCalendar=$schedule
Persistent=true
RandomizedDelaySec=60

[Install]
WantedBy=timers.target
EOF
  done
  echo "$chosen" >"$JOBS_CONF/enabled"      # not before: a choice that cannot be installed must not stop the next run too
  systemctl --user daemon-reload
  for name in $jobs; do
    systemctl --user enable --now "agent-job-$name.timer" >/dev/null
    echo "Job $name: scheduled ($(jq -r --arg n "$name" '.jobs[] | select(.name == $n) | .schedule_text // .schedule' "$JOBS_REGISTRY"))."
  done
  [[ -n $jobs ]] || echo "This VM runs no scheduled jobs."
  # Timers of a user run only while the user is logged in, unless the user lingers.
  if [[ -n $jobs && $(loginctl show-user "$USER" --property=Linger --value 2>/dev/null) != yes ]]; then
    sudo loginctl enable-linger "$USER"
  fi
}

# claude_full_login: whether Claude Code has its own sign-in (`claude auth login`), not
# only the long-lived token from setup-agent-auth.sh, which remote control refuses.
claude_full_login() {
  jq -e '.claudeAiOauth.refreshToken | strings | length > 0' "$HOME/.claude/.credentials.json" >/dev/null 2>&1 \
    && ! jq -e '.env.CLAUDE_CODE_OAUTH_TOKEN' "$HOME/.claude/settings.json" >/dev/null 2>&1
}

# Claude Code asks once, at a terminal, whether remote control may be turned on.
claude_remote_allowed() {
  jq -e '.remoteDialogSeen == true' "$HOME/.claude.json" >/dev/null 2>&1
}

# Remote control: Claude Code and Codex wait in the background from boot on, as systemd
# user services, and survive crashes and restarts. You connect from claude.ai/code or the
# Claude app, and from the Codex app; the sessions run here, in $WORKSPACE.
setup_remote_control() {
  step "Remote control for Claude Code and Codex (background services)"
  load_user_path
  local units="$HOME/.config/systemd/user"
  install -d -m 0755 "$units" "$WORKSPACE"
  # Claude Code asks once whether it may work in a folder. The service has no terminal
  # to ask on, so the workspace is marked as trusted here.
  if [[ -f $HOME/.claude.json ]]; then
    local tmp; tmp=$(mktemp "$HOME/.claude.json.XXXXXX")
    jq --arg w "$WORKSPACE" '.projects[$w] = ((.projects[$w] // {}) + {hasTrustDialogAccepted: true})' \
      "$HOME/.claude.json" >"$tmp" && chmod 600 "$tmp" && mv "$tmp" "$HOME/.claude.json"
  fi

  cat >"$units/agent-remote-claude.service" <<EOF
[Unit]
Description=Claude Code remote control (claude.ai/code and the Claude app)
After=network-online.target

[Service]
WorkingDirectory=%h/workspace
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/.local/bin/claude remote-control --capacity 4
Restart=always
RestartSec=30
UMask=0077

[Install]
WantedBy=default.target
EOF
  # Codex refuses to start its server while new files would be readable by others: UMask.
  cat >"$units/agent-remote-codex.service" <<EOF
[Unit]
Description=Codex remote control (the Codex app)
After=network-online.target

[Service]
WorkingDirectory=%h/workspace
ExecStart=/bin/bash -c '. "\$HOME/.nvm/nvm.sh" >/dev/null 2>&1; exec codex remote-control --no-daemon'
Restart=always
RestartSec=30
UMask=0077

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now agent-remote-codex.service >/dev/null
  systemctl --user restart agent-remote-codex.service
  if claude_full_login && claude_remote_allowed; then
    systemctl --user enable --now agent-remote-claude.service >/dev/null
    systemctl --user restart agent-remote-claude.service
  else
    systemctl --user disable --now agent-remote-claude.service >/dev/null 2>&1 || true
    if ! claude_full_login; then
      warn "Claude Code's remote control waits for a full sign-in: run 'claude auth login' in this VM, then setup-agent-auth.sh with the credentials again, then this script."
    else
      warn "Claude Code's remote control waits for your yes: in a terminal in this VM, run 'cd ~/workspace && claude remote-control', answer y, stop it with Ctrl-C, then run this script again."
    fi
  fi
  # A user's services run without anyone logged in only while the user lingers.
  if [[ $(loginctl show-user "$USER" --property=Linger --value 2>/dev/null) != yes ]]; then
    sudo loginctl enable-linger "$USER"
  fi
}

setup_firewall() {
  step "ufw firewall"
  sudo ufw default deny incoming
  sudo ufw default allow outgoing
  sudo ufw allow OpenSSH comment 'ssh'
  # Remove the 3389/tcp rules that earlier versions of this script added
  while sudo ufw status numbered | grep -q '3389/tcp'; do
    local n; n=$(sudo ufw status numbered | grep '3389/tcp' | head -n1 | sed -E 's/^\[ *([0-9]+)\].*/\1/')
    sudo ufw --force delete "$n" >/dev/null
  done
  sudo ufw deny "$CDP_PORT"/tcp comment 'never expose Chrome CDP'
  sudo ufw --force enable
}

final_notes() {
  step "Repo notes"
  if ((${#FALLBACKS[@]})); then
    echo "These third-party repos have no '$CODENAME' suite yet and were set to '$FALLBACK_CODENAME':"
    printf '  - %s\n' "${FALLBACKS[@]}"
  else
    echo "All codename-based third-party repos support '$CODENAME' natively (no noble fallback)."
  fi
  echo "Release-independent repos (no fallback needed): Google Chrome 'stable', GitHub CLI 'stable', Antigravity 'antigravity-debian'."
  if ((${#WARNINGS[@]})); then echo; echo "Warnings:"; printf '  - %s\n' "${WARNINGS[@]}"; fi

  cat <<EOF

${c_bold}Sign-ins left for you (none were done by this script):${c_off}
  Claude/Codex  subscription credentials: transfer your .env over SSH, then run
                './setup-agent-auth.sh /path/to/.env' (see README for preparation/download).
                Or sign in manually: 'claude auth login' and 'codex login --device-auth'.
  gh            put GH_TOKEN in that .env, or run 'gh auth login' and then 'gh auth setup-git'
  Antigravity   open it from the app menu -> sign in with your Google account
  Chrome        start 'Agent Chrome' from the app menu (profile $CHROME_PROFILE) and
                sign in to the sites the agents should use. Claude Code and Codex control
                it through their browser tool 'chrome-devtools' while it is open.
                Keep it a dedicated agent account, not your personal one.
  Mail          AGENT_MAIL_ADDRESS and AGENT_MAIL_APP_PASSWORD in that .env give the
                tool 'agent-mail' read-only access to the agents' mailbox. Only the
                scheduled job inbox-check uses it (AGENT_JOBS="inbox-check", one VM only).
  Tailscale     $( [[ $INSTALL_TAILSCALE == 1 ]] && echo "'sudo tailscale up' and open the printed URL" || echo "(not installed; re-run with INSTALL_TAILSCALE=1)" )
  Shared DB     on the HOST, './setup-host-db.sh --add-vm $(hostname)' gives this VM its login
                for the shared database and the 'agent-db' command (README, "Connect a VM").

${c_bold}Next:${c_off}
  - $RELOGIN_NOTE
  ${c_yellow}${c_bold}- Take the post-setup VM snapshot now.${c_off}
EOF
}

# --------------------------------------------------------------------------- main

main() {
  case ${1:-} in
    --check) . /etc/os-release; CODENAME=$VERSION_CODENAME; run_check; exit ;;
    --reset-identity) reset_identity "${2:-}"; exit ;;
    --db-client)
      preflight
      sudo install -d -m 0755 /etc/apt/keyrings
      setup_mongosh
      if ((${#FALLBACKS[@]})); then printf 'Note: %s\n' "${FALLBACKS[@]}"; fi
      echo "mongosh $(mongosh --version) is installed. Now, on the host: ./setup-host-db.sh --add-vm $(hostname)"
      exit ;;
    --memory)
      setup_vault_tool
      setup_jobs
      exit ;;
    --yes) ASSUME_YES=1 ;;
    "") ;;
    -h|--help) sed -n '2,/^$/p' "$0"; exit ;;
    *) die "unknown option $1 (see --help)" ;;
  esac

  exec > >(tee -a "$LOG") 2>&1
  echo "=== setup-agent-vm.sh $(date -Is) ==="
  preflight
  snapshot_reminder
  set_hostname
  remove_old_docker
  remove_old_desktop
  remove_old_hermes
  base_packages
  setup_swap
  setup_unattended_upgrades
  setup_chrome
  setup_antigravity
  setup_gh
  setup_mongosh
  setup_tailscale
  setup_node
  setup_uv
  setup_claude
  setup_codex
  setup_agent_chrome
  setup_browser_tool
  setup_mail_tool
  setup_vault_tool
  setup_jobs
  setup_remote_control
  setup_firewall
  run_check
  final_notes
  echo "Log: $LOG"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
