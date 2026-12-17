#!/usr/bin/env bash
# bootstrap.sh — the first command on a fresh agent VM.
#
# It needs only what Ubuntu Desktop ships (wget, sudo). It installs git and Claude Code,
# fetches this repo as a git checkout, signs Claude Code in and then hands over: Claude
# Code runs setup-agent-vm.sh, repairs the script when a step fails and commits the
# repair, so that the next VM does not hit the same problem. What Claude Code is told to
# do is in CLAUDE.md.
#
# Usage (in the VM's terminal, as your normal user, NOT root):
#   wget https://raw.githubusercontent.com/henrik253/agent-vm-setup/main/bootstrap.sh
#   NEW_HOSTNAME=agent-vm1 bash bootstrap.sh
#
# While it runs, your user has sudo without a password, because Claude Code cannot type
# one. That rule is removed when this script ends, however it ends.
#
# Re-runnable: run it again to continue an installation that was interrupted.
#
# Tunables (environment variables):
#   NEW_HOSTNAME, INSTALL_TAILSCALE, SWAP_GB, NVM_VERSION, CDP_PORT, MONGO_VERSION
#                                 handed on to setup-agent-vm.sh (described there)
#   CLAUDE_PERMISSION_MODE=auto   what Claude Code may do without asking you: auto (a
#                                 safety check judges each action) or manual (it asks
#                                 before every command)
#   REPO_URL=https://github.com/henrik253/agent-vm-setup.git
#   REPO_DIR=~/agent-vm-setup     where the checkout goes

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/henrik253/agent-vm-setup.git}"
REPO_DIR="${REPO_DIR:-$HOME/agent-vm-setup}"
CLAUDE_PERMISSION_MODE="${CLAUDE_PERMISSION_MODE:-auto}"
SUDOERS=/etc/sudoers.d/agent-vm-bootstrap
HAND_ON=(NEW_HOSTNAME INSTALL_TAILSCALE SWAP_GB NVM_VERSION CDP_PORT MONGO_VERSION)
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

c_bold=$'\e[1m'; c_yellow=$'\e[33m'; c_red=$'\e[31m'; c_off=$'\e[0m'
step() { printf '\n%s==> %s%s\n' "$c_bold" "$*" "$c_off"; }
warn() { printf '%sWARN: %s%s\n' "$c_yellow" "$*" "$c_off"; }
die()  { printf '%sERROR: %s%s\n' "$c_red" "$*" "$c_off" >&2; exit 1; }

[[ $EUID -ne 0 ]] || die "run as your normal user (it uses sudo where needed), not as root"
[[ -t 0 && -t 1 ]] || die "run it in a terminal ('bash bootstrap.sh'), not through a pipe: Claude Code needs the terminal"
. /etc/os-release
[[ ${ID:-} == ubuntu ]] || die "this script targets Ubuntu (found ${ID:-unknown})"

cat <<EOF

${c_yellow}${c_bold}SNAPSHOT REMINDER${c_off}
Take a VM snapshot NOW (before setup) so you can roll back.
EOF
read -r -p "Snapshot taken? Press Enter to continue, Ctrl-C to abort. " _

step "git and curl"
sudo apt-get update
sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y git curl ca-certificates

step "This repo"
if [[ -f $SCRIPT_DIR/setup-agent-vm.sh && $(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null) == "$SCRIPT_DIR" ]]; then
  REPO_DIR=$SCRIPT_DIR
  echo "Using the checkout this script is in: $REPO_DIR"
elif [[ -d $REPO_DIR/.git ]]; then
  # Pick up what earlier VMs repaired.
  git -C "$REPO_DIR" pull --ff-only || warn "could not update $REPO_DIR; going on with what is there"
elif [[ -e $REPO_DIR ]]; then
  die "$REPO_DIR exists but is not a git checkout. Move it away, or set REPO_DIR."
else
  # A real checkout, not a download: Claude Code commits its repairs in it.
  git clone "$REPO_URL" "$REPO_DIR"
fi

step "Claude Code"
export PATH="$HOME/.local/bin:$PATH"   # the installer puts it there and leaves PATH alone
if command -v claude >/dev/null; then
  echo "Already installed: $(claude --version)"
else
  curl -fsSL https://claude.ai/install.sh | bash
  command -v claude >/dev/null || die "the installer finished, but $HOME/.local/bin/claude is missing"
fi

step "Sign in to Claude Code"
if claude auth status >/dev/null 2>&1; then
  echo "Already signed in."
else
  cat <<EOF
Sign in with your Claude subscription. If no browser opens here, copy the link it
shows, open it on any device and paste the code back into this terminal.

EOF
  claude auth login --claudeai || true
  claude auth status >/dev/null 2>&1 || die "Claude Code is not signed in. Run 'claude auth login', then this script again."
fi

step "sudo without a password, until this script ends"
remove_sudo_rule() {
  if sudo -n rm -f "$SUDOERS" "$SUDOERS.tmp" 2>/dev/null; then
    echo "sudo asks for your password again."
  else
    warn "could not remove $SUDOERS. Remove it yourself: sudo rm $SUDOERS"
  fi
}
trap remove_sudo_rule EXIT
# Written under a name with a dot, which sudo ignores, and moved into place only after
# visudo accepted it: a broken file there would lock sudo.
printf '%s ALL=(ALL:ALL) NOPASSWD: ALL\n' "$(id -un)" | sudo install -m 0440 /dev/stdin "$SUDOERS.tmp"
sudo visudo -cf "$SUDOERS.tmp" >/dev/null || die "the sudo rule did not pass visudo's check"
sudo mv "$SUDOERS.tmp" "$SUDOERS"
sudo -n true || die "sudo still asks for a password"

step "Claude Code takes over"
setup_cmd="./setup-agent-vm.sh --yes"
for name in "${HAND_ON[@]}"; do
  if [[ -n ${!name:-} ]]; then setup_cmd="$name=$(printf '%q' "${!name}") $setup_cmd"; fi
done
cat <<EOF
Claude Code now installs the rest. Setup command: $setup_cmd
On its first start it may ask for a colour theme and whether you trust this folder.
If it then waits with an empty prompt, type:  install this VM
When it reports that it is done, leave it with /exit and this script finishes.

EOF
cd "$REPO_DIR"
claude --permission-mode "$CLAUDE_PERMISSION_MODE" \
  "Install this VM: follow \"Installing an agent VM\" in CLAUDE.md. The setup command is: $setup_cmd" \
  || warn "Claude Code ended with an error"

# The state of the VM itself, whatever Claude Code reported.
./setup-agent-vm.sh --check || warn "the check could not run"

step "Repairs Claude Code made to the scripts"
if [[ -n $(git status --porcelain) ]]; then
  warn "there are changes that are not committed:"
  git status --short
fi
if unpushed=$(git log --oneline '@{upstream}..HEAD' 2>/dev/null) && [[ -n $unpushed ]]; then
  echo "Committed here, not yet on GitHub:"
  echo "$unpushed" | sed 's/^/  /'
  echo "Push them once gh is signed in on this VM (README, \"Connect a VM\"), so the next VM gets them:"
  echo "  cd $REPO_DIR && git push"
elif [[ -z $(git status --porcelain) ]]; then
  echo "None waiting: nothing to push."
fi

cat <<EOF

${c_bold}Next:${c_off}
  - Log out and in again (or reboot), so new terminals find the installed tools.
  - On the host: connect this VM (README, "Connect a VM").
  - Back here: the remaining sign-ins (README, "Remaining sign-ins"), then the
    post-setup snapshot.
EOF
