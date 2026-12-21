#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
root=$HOME/.local/state/agent-updates
install -d -m700 "$root"
if [[ ${1:-} == vm ]]; then
  test -d "$HOME/.local/share/agent-monitor/collector"
  install -m600 update_{gate,vm}.py "$root"
  python3 "$root/update_gate.py" install
  echo 'Restart existing CLI sessions when finished and approve hooks in both clients before enabling.'
  exit
fi
if [[ ${1:-} == enable-vm ]]; then
  test -f "$root/update_gate.py"
  (source ../setup-agent-vm.sh; setup_jobs)
  touch "$root/enrolled"
  exit
fi
gh auth status
install -m600 update_host.py "$root"
port=$(sed -n 's/^MONITOR_PORT=//p' ~/.config/agent-vm/monitor.env)
echo "${port:-8080}" > "$root/port"
if [[ ! -L $root/current ]]; then
  old=$(systemctl show agent-monitor -p WorkingDirectory --value)
  test -x "$old/.venv/bin/python"
  ln -s "$(dirname "$(dirname "$old")")" "$root/current"
fi
sudo mkdir -p /etc/systemd/system/agent-monitor.service.d
sudo tee /etc/systemd/system/agent-monitor.service.d/releases.conf >/dev/null <<UNIT
[Service]
WorkingDirectory=$root/current/monitor/server
ExecStart=
ExecStart="$root/current/monitor/server/.venv/bin/python" -m agent_monitor
UNIT
rule=$(mktemp)
trap 'rm -f "$rule"' EXIT
echo "$(id -un) ALL=(root) NOPASSWD: /usr/bin/systemctl restart agent-monitor.service" > "$rule"
sudo visudo -cf "$rule"
sudo install -o root -g root -m440 "$rule" /etc/sudoers.d/agent-monitor-restart
sudo systemctl daemon-reload
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/agent-updates.service <<UNIT
[Service]
Type=oneshot
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 "$root/update_host.py"
TimeoutStartSec=20min
UMask=0077
UNIT
cat > ~/.config/systemd/user/agent-updates.timer <<UNIT
[Timer]
OnActiveSec=5s
OnUnitInactiveSec=60s
AccuracySec=2s
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now agent-updates.timer
