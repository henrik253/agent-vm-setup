#!/usr/bin/env bash
# Runs INSIDE a VM as its normal user. The host's `setup-host-monitor.sh --add-vm` feeds
# it over SSH, after it has copied the collector to
# ~/.local/share/agent-monitor/collector.tgz. It holds no secrets and needs no sudo.
#
# It installs the collector: a small program that reads the session logs of the agents
# in this VM (it never changes them) and reports what they do to the monitor on the
# host, through this VM's login for the shared database. It runs as a service of this
# user. Run again, it replaces the collector with the copy the host sent.
#
# Usage: enroll-vm-monitor.sh [VM_NAME]      (VM_NAME defaults to the hostname)
set -euo pipefail

vm=${1:-$(hostname)}
user=${USER:-$(id -un)}
base="$HOME/.local/share/agent-monitor"
archive="$base/collector.tgz"
dir="$base/collector"
unit="$HOME/.config/systemd/user/agent-collector.service"
export PATH="$HOME/.local/bin:$PATH"
# Over SSH these are not always set, and `systemctl --user` and `gsettings` need them.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

die()  { echo "ERROR: $*" >&2; exit 1; }
note() { echo "NOTE: $*" >&2; }

[[ $vm =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "invalid VM name '$vm'"
command -v uv >/dev/null \
  || die "uv is missing in this VM. Run setup-agent-vm.sh in the VM, then repeat --add-vm on the host."
grep -q '^AGENT_DB_URI=mongodb://' "$HOME/.config/agent-vm/db.env" 2>/dev/null \
  || die "this VM has no login for the shared database. On the host, run first: ./setup-host-db.sh --add-vm $vm"
[[ -s $archive ]] || die "$archive is missing. This script is started by the host: ./setup-host-monitor.sh --add-vm $vm"

# Unpack and install next to the running copy, then swap the two. An update that fails
# on the way leaves the old collector in place and running.
new=$(mktemp -d "$base/collector.new.XXXXXX")
trap 'rm -rf "$new"' EXIT
tar -xzf "$archive" -C "$new" --strip-components=1
[[ -f $new/agent_collector/__main__.py && -f $new/pyproject.toml && -f $new/uv.lock ]] \
  || die "the archive from the host does not hold the collector"
# --locked: exactly the package versions the host's checkout names.
(cd "$new" && uv sync --locked --quiet) \
  || die "uv could not install the collector's packages. Does this VM reach the internet?"
works() { (cd "$1" && .venv/bin/python -c 'import pymongo, agent_collector') >/dev/null 2>&1; }
works "$new" || die "the collector's Python environment was installed but does not start"
rm -rf "$dir.old"
if [[ -d $dir ]]; then mv "$dir" "$dir.old"; fi
mv "$new" "$dir"
# The environment holds the packages and not its own path, so it moves with the
# directory. Should that ever stop being true, the old collector comes back.
if ! works "$dir"; then
  rm -rf "$dir"
  if [[ -d $dir.old ]]; then mv "$dir.old" "$dir"; fi
  die "the new collector does not start from $dir; the one that was there is back in place"
fi
rm -rf "$dir.old" "$archive"

mkdir -p "$(dirname "$unit")"
cat >"$unit" <<EOF
# Written by agent-vm-setup (setup-host-monitor.sh --add-vm). The next run overwrites changes.
[Unit]
Description=Agent monitor collector (reports this VM's agent sessions to the host)

[Service]
WorkingDirectory=$dir
ExecStart="$dir/.venv/bin/python" -m agent_collector
# The host may be off or restarting; the collector continues where it stopped.
Restart=always
RestartSec=10
# Watching the agents must never slow them down.
Nice=10

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload \
  || die "this user's systemd does not answer. Log in to the VM's desktop once, then repeat --add-vm on the host."
systemctl --user enable agent-collector.service >/dev/null 2>&1 || die "could not enable the collector's service"
systemctl --user restart agent-collector.service || die "could not start the collector's service"
sleep 3
if ! systemctl --user is-active --quiet agent-collector.service; then
  journalctl --user -u agent-collector.service -n 20 --no-pager >&2 || true
  die "the collector did not stay running (its last messages are above)"
fi
echo "The collector runs in $vm."

# A user's services stop when the user logs out, unless the user "lingers". Turning
# that on for oneself needs no root.
if [[ $(loginctl show-user "$user" --property=Linger --value 2>/dev/null) != yes ]]; then
  loginctl enable-linger "$user" 2>/dev/null || true
  if [[ $(loginctl show-user "$user" --property=Linger --value 2>/dev/null) != yes ]]; then
    note "the collector runs only while '$user' is logged in to this VM. To keep it running always, run in the VM: sudo loginctl enable-linger $user"
  fi
fi

# The dashboard shows this VM's screen. A blanked or locked screen would show nothing.
if command -v gsettings >/dev/null && [[ -S $XDG_RUNTIME_DIR/bus ]]; then
  export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
  if gsettings set org.gnome.desktop.session idle-delay 0 2>/dev/null \
     && gsettings set org.gnome.desktop.screensaver lock-enabled false 2>/dev/null; then
    echo "The desktop of $vm no longer blanks or locks its screen when idle."
  else
    note "could not turn off screen blanking. In the VM: Settings, Power, 'Screen Blank': Never; and Privacy, Screen Lock: off."
  fi
else
  note "screen blanking was left as it is (no desktop session to talk to). In the VM: Settings, Power, 'Screen Blank': Never; and Privacy, Screen Lock: off."
fi
