#!/usr/bin/env bash
# setup-host-firewall.sh — turns on the host's firewall (ufw) and limits what the agent
# VMs can reach. Runs on the HOST, not in a VM.
#
# From the VMs' network, the host then answers only DNS, DHCP and the shared MongoDB.
# The VMs still reach the internet, but no private address: not your home network, not
# your router. Devices in your own network keep reaching the dashboard and the ports
# named in LAN_ALLOW.
#
# Re-runnable: it takes its own rules out and puts them back in the right order.
#
# Usage (as your normal user, NOT root; it calls sudo itself):
#   ./setup-host-firewall.sh            turn the firewall on, then the check
#   ./setup-host-firewall.sh --check    show the firewall's state
#
# Tunables (environment variables):
#   DB_BRIDGE=virbr0          the VMs' network interface; taken from setup-host-db.sh
#   LAN_ALLOW="22/tcp"        ports of this machine that devices in private networks may
#                             reach, besides the dashboard. For example, with Remote Mouse:
#                             LAN_ALLOW="22/tcp 1978:1979/tcp 1978/udp"
#   VM_LAN_ACCESS=0|1         1 lets the VMs reach private addresses (your network) again

set -euo pipefail

DB_BRIDGE="${DB_BRIDGE:-$(sed -n 's/^# VM bridge: //p' /etc/mongod.conf 2>/dev/null || true)}"
DB_BRIDGE="${DB_BRIDGE:-virbr0}"
LAN_ALLOW="${LAN_ALLOW-22/tcp}"
VM_LAN_ACCESS="${VM_LAN_ACCESS:-0}"
DB_PORT=27017
MONITOR_PORT=$(sed -n 's/^MONITOR_PORT=//p' "$HOME/.config/agent-vm/monitor.env" 2>/dev/null | head -n1)
MONITOR_BIND=$(sed -n 's/^MONITOR_BIND=//p' "$HOME/.config/agent-vm/monitor.env" 2>/dev/null | head -n1)
PRIVATE_NETS=(10.0.0.0/8 172.16.0.0/12 192.168.0.0/16)

c_bold=$'\e[1m'; c_green=$'\e[32m'; c_red=$'\e[31m'; c_off=$'\e[0m'
step() { printf '\n%s==> %s%s\n' "$c_bold" "$*" "$c_off"; }
die()  { printf '%sERROR: %s%s\n' "$c_red" "$*" "$c_off" >&2; exit 1; }

run_check() {
  step "Host firewall (ufw)"
  local status; status=$(sudo ufw status verbose 2>/dev/null) || die "ufw is not installed (sudo apt install ufw)"
  if grep -q 'Status: active' <<<"$status"; then
    printf '  %s\n' "${c_green}active${c_off}"
    printf '%s\n' "$status" | sed -n '/^Default:/p; /^To /,$p' | sed 's/^/  /'
  else
    printf '  %s\n' "${c_red}inactive: every port of this machine is open to the VMs and to the network it is in${c_off}"
  fi
}

# again RULE...: take the rule out if it is there, so that adding it puts it in its place.
again() { sudo ufw delete "$@" >/dev/null 2>&1 || true; }

setup() {
  [[ $EUID -ne 0 ]] || die "run as your normal user (it uses sudo where needed), not as root"
  command -v ufw >/dev/null || sudo env DEBIAN_FRONTEND=noninteractive apt-get -y install ufw
  ip link show "$DB_BRIDGE" >/dev/null 2>&1 || die "there is no interface '$DB_BRIDGE'; set DB_BRIDGE to the bridge your VMs use"
  local net port spec

  step "From your own network: the dashboard and LAN_ALLOW"
  sudo ufw default deny incoming
  sudo ufw default allow outgoing
  for net in "${PRIVATE_NETS[@]}"; do
    for spec in $LAN_ALLOW; do
      [[ $spec =~ ^[0-9]+(:[0-9]+)?/(tcp|udp)$ ]] || die "LAN_ALLOW: '$spec' is not PORT/tcp, PORT/udp or FIRST:LAST/tcp"
      sudo ufw allow from "$net" to any port "${spec%/*}" proto "${spec#*/}" comment 'private networks only'
    done
    if [[ -n $MONITOR_PORT && $MONITOR_BIND != 127.0.0.1 ]]; then
      sudo ufw allow from "$net" to any port "$MONITOR_PORT" proto tcp comment 'agent monitor, private networks only'
    fi
  done

  step "From the VMs ($DB_BRIDGE): DNS, DHCP and the shared database, nothing else"
  # ufw takes the first rule that matches, and the VMs' network lies inside
  # 192.168.0.0/16, which the rules above let in. So these go to the top: first the
  # rule that refuses the VMs, then, above it, the three things they need.
  local deny=(deny in on "$DB_BRIDGE") dns_udp dns_tcp dhcp db
  dns_udp=(allow in on "$DB_BRIDGE" to any port 53 proto udp)
  dns_tcp=(allow in on "$DB_BRIDGE" to any port 53 proto tcp)
  dhcp=(allow in on "$DB_BRIDGE" to any port 67 proto udp)
  db=(allow in on "$DB_BRIDGE" to any port "$DB_PORT" proto tcp)
  again "${deny[@]}"; again "${dns_udp[@]}"; again "${dns_tcp[@]}"; again "${dhcp[@]}"; again "${db[@]}"
  sudo ufw prepend "${deny[@]}" comment 'agent VMs: nothing else on this machine'
  sudo ufw prepend "${db[@]}" comment 'agent VMs to the shared MongoDB'
  sudo ufw prepend "${dhcp[@]}" comment 'agent VMs: DHCP'
  sudo ufw prepend "${dns_tcp[@]}" comment 'agent VMs: DNS'
  sudo ufw prepend "${dns_udp[@]}" comment 'agent VMs: DNS'

  step "Through this machine: the VMs reach the internet, not private networks"
  # ufw drops forwarded traffic unless a route rule allows it; without the last rule
  # here the VMs would have no network at all.
  again route allow in on "$DB_BRIDGE"
  for net in "${PRIVATE_NETS[@]}"; do again route deny in on "$DB_BRIDGE" to "$net"; done
  if [[ $VM_LAN_ACCESS != 1 ]]; then
    for net in "${PRIVATE_NETS[@]}"; do
      sudo ufw route deny in on "$DB_BRIDGE" to "$net" comment 'agent VMs must not reach private networks'
    done
  fi
  sudo ufw route allow in on "$DB_BRIDGE" comment 'agent VMs to the internet'

  sudo ufw --force enable
  run_check
}

case ${1:-} in
  --check) run_check ;;
  "") setup ;;
  -h|--help) sed -n '2,/^$/p' "$0" ;;
  *) die "unknown option $1 (see --help)" ;;
esac
