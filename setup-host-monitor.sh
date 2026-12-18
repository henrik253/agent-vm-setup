#!/usr/bin/env bash
# setup-host-monitor.sh — the agent monitor: a web dashboard that shows what the agents
# in the VMs are doing. Runs on the HOST, not in a VM, after setup-host-db.sh.
#
# A small collector in each VM reads the agents' own session logs and stores what
# happens in the shared MongoDB. The server installed here reads that, takes the
# pictures of the VMs' screens and serves the dashboard: in your network and, if this
# machine is in a tailnet, over Tailscale. One password protects it. The agent VMs
# themselves are refused.
#
# Re-runnable: every step checks before acting. Run it again after `git pull` to update.
#
# Usage (as your normal user, NOT root; it calls sudo itself):
#   ./setup-host-monitor.sh                 install or update the monitor, then the check
#   ./setup-host-monitor.sh --add-vm NAME [SSH_TARGET]
#                                           install the collector in VM NAME over SSH
#                                           (SSH_TARGET defaults to NAME). The VM needs its
#                                           database login first: setup-host-db.sh --add-vm.
#                                           Run it again to update the VM's collector.
#   ./setup-host-monitor.sh --set-password  change the dashboard's password
#   ./setup-host-monitor.sh --check         service, addresses, database, VMs, screens
#
# Tunables (environment variables; remembered after the first run):
#   MONITOR_PORT=8080            port of the dashboard
#   MONITOR_BIND=0.0.0.0         0.0.0.0: reachable in your network and over Tailscale;
#                                127.0.0.1: over Tailscale only (for a laptop that is
#                                taken to networks you do not trust)
#   MONITOR_RETENTION_DAYS=30    how long the agents' steps are kept
#   MONITOR_LIBVIRT_URI=qemu:///system   where `virsh` finds the VMs
#   MONITOR_VM_DOMAINS=          only if a VM's libvirt name differs from its VM name:
#                                "agent-vm1=ubuntu26.04,agent-vm2=second"
# Not remembered:
#   INSTALL_TAILSCALE=0|1        install Tailscale if it is missing
#   MONITOR_PASSWORD=...         the dashboard's password, instead of being asked for it
#   DB_BRIDGE=virbr0             the VMs' network interface; taken from setup-host-db.sh

set -euo pipefail

CONF_DIR="$HOME/.config/agent-vm"
MONITOR_ENV="$CONF_DIR/monitor.env"
ADMIN_ENV="$CONF_DIR/host-db-admin.env"
# Empty, not unbound, when the text is eval-ed (as the tests do): then the current folder.
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]-}")" && pwd)
SERVER_DIR="$SCRIPT_DIR/monitor/server"
WEB_DIR="$SCRIPT_DIR/monitor/web"
UNIT=/etc/systemd/system/agent-monitor.service

# A value from the settings file, as written by an earlier run. Nothing if there is none.
conf() { { sed -n "s/^$1=//p" "$MONITOR_ENV" 2>/dev/null || true; } | head -n1; }

PREVIOUS_PORT=$(conf MONITOR_PORT)   # to close it in the firewall if another port is chosen now
MONITOR_PORT="${MONITOR_PORT:-$PREVIOUS_PORT}";                               MONITOR_PORT="${MONITOR_PORT:-8080}"
MONITOR_BIND="${MONITOR_BIND:-$(conf MONITOR_BIND)}";                         MONITOR_BIND="${MONITOR_BIND:-0.0.0.0}"
MONITOR_RETENTION_DAYS="${MONITOR_RETENTION_DAYS:-$(conf MONITOR_RETENTION_DAYS)}"; MONITOR_RETENTION_DAYS="${MONITOR_RETENTION_DAYS:-30}"
MONITOR_LIBVIRT_URI="${MONITOR_LIBVIRT_URI:-$(conf MONITOR_LIBVIRT_URI)}";    MONITOR_LIBVIRT_URI="${MONITOR_LIBVIRT_URI:-qemu:///system}"
MONITOR_VM_DOMAINS="${MONITOR_VM_DOMAINS-$(conf MONITOR_VM_DOMAINS)}"
INSTALL_TAILSCALE="${INSTALL_TAILSCALE:-0}"
NVM_VERSION="${NVM_VERSION:-v0.40.3}"
DB_BRIDGE="${DB_BRIDGE:-$(sed -n 's/^# VM bridge: //p' /etc/mongod.conf 2>/dev/null || true)}"
DB_BRIDGE="${DB_BRIDGE:-virbr0}"
DB_PORT=27017
DB_NAME=agents
MONITOR_DB=agents_monitor
# The server's own database login. A VM's login is named after the VM, and no VM name
# starts with an underscore, so the two cannot collide.
DB_LOGIN=_monitor
WRITER_ROLE=agentMonitorWriter
FALLBACK_CODENAME="noble"
PRIVATE_NETS=(10.0.0.0/8 172.16.0.0/12 192.168.0.0/16)   # who may open the dashboard, if ufw is active
LOCAL_URI="mongodb://127.0.0.1:$DB_PORT/$DB_NAME?directConnection=true&serverSelectionTimeoutMS=5000"

WARNINGS=()
TAILSCALE_URL=""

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

bridge_cidr() {  # the bridge's address with its prefix, e.g. 192.168.122.1/24; nothing if it is down
  { ip -4 -o addr show dev "$DB_BRIDGE" 2>/dev/null || true; } | awk '{print $4; exit}'
}

# The network the VMs sit in. The server refuses every client from it.
vm_network() {
  local cidr; cidr=$(bridge_cidr)
  if [[ -n $cidr ]]; then
    python3 -c 'import ipaddress, sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$cidr"
  else
    conf MONITOR_BLOCKED_NETS   # the bridge is down right now: keep what an earlier run found
  fi
}

admin_pw() { sed -n 's/^MONGO_ADMIN_PW=//p' "$ADMIN_ENV" 2>/dev/null; }

# Whether the ufw firewall is on. Its answer is taken whole before it is searched: a
# search that stops reading at the first hit can make ufw fail, and with `pipefail`
# that would look like "not on".
ufw_active() {
  local status
  command -v ufw >/dev/null || return 1
  status=$(sudo ufw status 2>/dev/null) || return 1
  grep -q 'Status: active' <<<"$status"
}

# mongosh on this host's MongoDB, as admin. Passwords travel in the environment, never in
# the arguments, where `ps` would show them.
AUTH_JS='db.getSiblingDB("admin").auth("admin", process.env.MONGO_ADMIN_PW);'
admin_msh() { MONGO_ADMIN_PW=$(admin_pw) mongosh "$LOCAL_URI" --quiet --eval "$AUTH_JS $1" </dev/null; }

need_database() {
  command -v mongosh >/dev/null && [[ -n $(admin_pw) ]] \
    || die "the shared database is not set up on this machine yet. Run ./setup-host-db.sh first."
  admin_msh '1' >/dev/null 2>&1 \
    || die "the shared database does not answer, or the admin login in $ADMIN_ENV does not work. Check with: ./setup-host-db.sh --check"
}

# set_conf NAME VALUE: replace or add one line of the settings file. The value travels in
# the environment and is written as it is: it may hold '$' and '/'.
set_conf() {
  local tmp; tmp=$(mktemp "$MONITOR_ENV.XXXXXX")
  NAME=$1 VALUE=$2 awk '
    BEGIN { name = ENVIRON["NAME"]; value = ENVIRON["VALUE"] }
    index($0, name "=") == 1 { print name "=" value; done = 1; next }
    { print }
    END { if (!done) print name "=" value }' "$MONITOR_ENV" >"$tmp"
  mv "$tmp" "$MONITOR_ENV"
}

# Asks for the dashboard's password and prints its hash. Only the hash is stored.
new_password_hash() {
  local pw=${MONITOR_PASSWORD:-} again
  if [[ -z $pw ]]; then
    [[ -t 0 ]] || die "there is no terminal to ask for the dashboard's password. Set MONITOR_PASSWORD in the environment instead."
    read -rs -p "Password for the dashboard (at least 10 characters): " pw; echo >&2
    read -rs -p "The same password once more: " again; echo >&2
    [[ $pw == "$again" ]] || die "the two passwords differ"
  fi
  # printf is part of bash, so the password is in no program's arguments.
  printf '%s\n' "$pw" | python3 "$SERVER_DIR/agent_monitor/auth.py" hash \
    || die "the password was not accepted (see above)"
}

# Sets PASSWORD_HASH: the stored one, or a new one on the first run and whenever
# MONITOR_PASSWORD is given. It runs before the long steps, so that the script asks its
# one question at the start and can then be left alone.
choose_password() {
  PASSWORD_HASH=$(conf MONITOR_PASSWORD_HASH)
  if [[ -z $PASSWORD_HASH || -n ${MONITOR_PASSWORD:-} ]]; then
    step "Password for the dashboard"
    PASSWORD_HASH=$(new_password_hash)
    echo "Only a hash of it is stored. To change it later: $0 --set-password"
  fi
  # Nothing that runs after this needs the password: not apt, not the installers of uv
  # and nvm, not the build scripts of npm packages.
  unset MONITOR_PASSWORD
}


# --------------------------------------------------------------------------- check

run_check() {
  load_user_path
  local fmt='  %-18s %s\n' state listen code ip level label text url
  step "Agent monitor"
  state=$(systemctl is-active agent-monitor 2>/dev/null || true)
  if [[ $state == active ]]; then printf "$fmt" "agent-monitor" "${c_green}running${c_off}"
  else printf "$fmt" "agent-monitor" "${c_red}${state:-missing}${c_off} (journalctl -u agent-monitor)"; fi

  listen=$({ ss -Hltn "sport = :$MONITOR_PORT" 2>/dev/null || true; } | awk '{print $4}' | sort -u)
  if [[ -z $listen ]]; then printf "$fmt" "listening on" "${c_red}nothing${c_off}"
  else printf "$fmt" "listening on" "$(echo $listen)"; fi

  code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$MONITOR_PORT/api/overview" || true)
  if [[ $code == 401 ]]; then printf "$fmt" "login" "${c_green}asked for${c_off}"
  else printf "$fmt" "login" "${c_red}the server answered $code where it should ask for the login (401)${c_off}"; fi

  # This machine's own address on the VM bridge lies in the VMs' network. A request sent
  # from it must be refused, exactly as a request from a VM is.
  ip=$(bridge_cidr); ip=${ip%/*}
  if [[ -n $ip ]]; then
    code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' --interface "$ip" "http://$ip:$MONITOR_PORT/api/me" || true)
    case $code in
      403) printf "$fmt" "agent VMs" "${c_green}refused (answer 403 on $DB_BRIDGE)${c_off}" ;;
      000) printf "$fmt" "agent VMs" "${c_green}cannot connect (nothing listens on $DB_BRIDGE)${c_off}" ;;
      *)   printf "$fmt" "agent VMs" "${c_red}EXPOSED: a request from the VMs' network got the answer $code${c_off}" ;;
    esac
  else
    printf "$fmt" "agent VMs" "${c_yellow}not tested: $DB_BRIDGE has no address right now${c_off}"
  fi

  if [[ -x $SERVER_DIR/.venv/bin/python && -s $MONITOR_ENV ]]; then
    while IFS=$'\t' read -r level label text; do
      case $level in
        ok)   printf "$fmt" "$label" "${c_green}$text${c_off}" ;;
        bad)  printf "$fmt" "$label" "${c_red}$text${c_off}" ;;
        note) printf "$fmt" "$label" "$text" ;;
        *)    printf '  %s\n' "${c_red}$level${c_off}" ;;   # not one of its lines: an error message
      esac
    done < <(cd "$SERVER_DIR" && .venv/bin/python -m agent_monitor --check 2>&1 || true)
  else
    printf "$fmt" "database, VMs" "${c_red}the monitor is not installed yet: run $0${c_off}"
  fi

  if ufw_active; then
    # ufw takes the first rule that matches, so the rule that keeps the VMs out has to
    # stand above the rules that let the private networks in.
    case $(sudo ufw status | awk -v deny="^$MONITOR_PORT/tcp on $DB_BRIDGE +DENY" -v allow="^$MONITOR_PORT/tcp +ALLOW" '
             $0 ~ deny && !d { d = NR }  $0 ~ allow && !a { a = NR }
             END { print !d ? "missing" : (a && a < d) ? "late" : "first" }') in
      first) printf "$fmt" "ufw" "denies port $MONITOR_PORT on $DB_BRIDGE" ;;
      late)  printf "$fmt" "ufw" "${c_red}the rule that denies port $MONITOR_PORT on $DB_BRIDGE comes after a rule that allows it: run $0 again${c_off}" ;;
      *)     printf "$fmt" "ufw" "${c_red}active, without the rule that denies port $MONITOR_PORT on $DB_BRIDGE: run $0 again${c_off}" ;;
    esac
  fi

  step "Addresses"
  if [[ $MONITOR_BIND == 0.0.0.0 ]]; then
    # The address this machine uses towards the rest of your network. Nothing is sent:
    # the question only goes to this machine's own routing table.
    ip=$({ ip -4 route get 1.1.1.1 2>/dev/null || true; } | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')
    if [[ -n $ip ]]; then printf "$fmt" "your network" "http://$ip:$MONITOR_PORT"
    else printf "$fmt" "your network" "${c_yellow}this machine has no network connection right now${c_off}"; fi
  else
    printf "$fmt" "your network" "not served (MONITOR_BIND=127.0.0.1): Tailscale only"
  fi
  if command -v tailscale >/dev/null; then
    url=$(tailscale_url)
    if [[ -n $url ]] && { sudo tailscale serve status 2>/dev/null || true; } | grep -q ":$MONITOR_PORT"; then printf "$fmt" "Tailscale" "$url"
    elif [[ -n $url ]]; then printf "$fmt" "Tailscale" "${c_yellow}signed in, but not serving the monitor: sudo tailscale serve --bg $MONITOR_PORT${c_off}"
    else printf "$fmt" "Tailscale" "${c_yellow}installed, not signed in: sudo tailscale up${c_off}"; fi
  else
    printf "$fmt" "Tailscale" "not installed (run again with INSTALL_TAILSCALE=1)"
  fi
}

# https://<machine>.<tailnet>.ts.net, or nothing if this machine is in no tailnet.
tailscale_url() {
  { tailscale status --json 2>/dev/null || true; } | python3 -c '
import json, sys
try:
    name = (json.load(sys.stdin).get("Self") or {}).get("DNSName", "").rstrip(".")
except ValueError:
    name = ""
print(f"https://{name}" if name else "")'
}

# --------------------------------------------------------------------------- VMs

add_vm() {
  local name=${1:-} target=${2:-${1:-}} rc=0 before seen i
  [[ $name =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] \
    || die "usage: $0 --add-vm NAME [SSH_TARGET]   (NAME: letters, digits, '.', '_' and '-')"
  [[ -f $SCRIPT_DIR/scripts/enroll-vm-monitor.sh ]] || die "scripts/enroll-vm-monitor.sh is missing next to this script"
  [[ -s $MONITOR_ENV ]] || die "the monitor is not installed on this machine yet: run $0 without arguments first"
  need_database

  step "Collector in $name"
  [[ $(VM=$name admin_msh 'db.getSiblingDB("admin").getUser(process.env.VM) ? "yes" : "no"') == yes ]] \
    || die "'$name' has no database login yet. Run first: ./setup-host-db.sh --add-vm $name"
  ssh "$target" 'export PATH="$HOME/.local/bin:$PATH"; command -v uv >/dev/null' || rc=$?
  case $rc in
    0) ;;
    255) die "cannot reach '$target' over SSH (README, \"Reach the VMs over SSH\")" ;;
    *) die "uv is missing in '$target'. Run setup-agent-vm.sh there first." ;;
  esac

  # The VM's login may add to the monitor's database, and nothing more: it cannot read
  # there. The agents share that login with the collector, and one VM's agents are not
  # meant to read the conversations of another's.
  VM=$name ROLE=$WRITER_ROLE admin_msh '
    db.getSiblingDB("admin").grantRolesToUser(process.env.VM, [{role: process.env.ROLE, db: "admin"}]);' >/dev/null \
    || die "could not give the login of '$name' access to the monitor's database; check with: $0 --check"

  before=$(vm_seen "$name")
  # The collector comes from this checkout, so host and VMs always run the same version.
  tar -C "$SCRIPT_DIR/monitor" --exclude=.venv --exclude=__pycache__ -czf - collector \
    | ssh "$target" 'umask 077; mkdir -p ~/.local/share/agent-monitor && cat > ~/.local/share/agent-monitor/collector.tgz' \
    || die "could not copy the collector to '$target'"
  ssh "$target" bash -s -- "$name" <"$SCRIPT_DIR/scripts/enroll-vm-monitor.sh" \
    || die "'$target' did not finish installing the collector (see above). Run this command again."

  printf 'Waiting for the first report from %s ' "$name"
  for i in {1..30}; do
    seen=$(vm_seen "$name")
    if ((seen > before)); then
      printf '\n%s reports to the monitor. Its agents show up on the dashboard within a minute.\n' "$name"
      return 0
    fi
    printf '.'; sleep 2
  done
  echo
  die "the collector in '$name' was started, but no report arrived within a minute. Look in the VM: journalctl --user -u agent-collector -n 30"
}

# When a VM's collector last reported, as seconds since 1970 on the database's clock. 0 if never.
vm_seen() {
  VM=$1 MON_DB=$MONITOR_DB admin_msh '
    const vm = db.getSiblingDB(process.env.MON_DB).vms.findOne({_id: process.env.VM});
    print(vm && vm.seen_at ? Math.floor(vm.seen_at.getTime() / 1000) : 0);' 2>/dev/null | tail -n1 | grep -E '^[0-9]+$' || echo 0
}

set_password() {
  [[ -s $MONITOR_ENV ]] || die "the monitor is not installed on this machine yet: run $0 without arguments first"
  local hash; hash=$(new_password_hash)
  unset MONITOR_PASSWORD
  set_conf MONITOR_PASSWORD_HASH "$hash"
  sudo systemctl restart agent-monitor
  echo "The dashboard has a new password. Everyone who was signed in has to sign in again."
}

# --------------------------------------------------------------------------- setup steps

preflight() {
  [[ $EUID -ne 0 ]] || die "run as your normal user (it uses sudo where needed), not as root"
  . /etc/os-release
  [[ ${ID:-} == ubuntu ]] || die "this script targets Ubuntu (found ${ID:-unknown})"
  CODENAME=$VERSION_CODENAME
  ARCH=$(dpkg --print-architecture)
  [[ $VERSION_ID == 26.04 ]] || warn "written for Ubuntu 26.04, this is $VERSION_ID ($CODENAME) — continuing"
  [[ $MONITOR_PORT =~ ^[0-9]+$ ]] && ((MONITOR_PORT >= 1024 && MONITOR_PORT <= 65535)) \
    || die "MONITOR_PORT must be a number from 1024 to 65535 (it is '$MONITOR_PORT')"
  [[ $MONITOR_RETENTION_DAYS =~ ^[0-9]+$ ]] && ((MONITOR_RETENTION_DAYS >= 1 && MONITOR_RETENTION_DAYS <= 3650)) \
    || die "MONITOR_RETENTION_DAYS must be a number of days from 1 to 3650 (it is '$MONITOR_RETENTION_DAYS')"
  # Both choices keep 127.0.0.1 served, which is where Tailscale hands its requests over.
  [[ $MONITOR_BIND == 0.0.0.0 || $MONITOR_BIND == 127.0.0.1 ]] \
    || die "MONITOR_BIND must be 0.0.0.0 (your network and Tailscale) or 127.0.0.1 (Tailscale only); it is '$MONITOR_BIND'"
  [[ -d $SERVER_DIR && -d $WEB_DIR && -d $SCRIPT_DIR/monitor/collector ]] || die "the monitor/ directory is missing next to this script"
  need_database
  VM_NETWORK=$(vm_network)
  [[ -n $VM_NETWORK ]] || die "the interface '$DB_BRIDGE' has no IPv4 address, so the VMs' network is not known. Start libvirt's network ('virsh net-start default'), or set DB_BRIDGE to the bridge your VMs use."
  echo "Ubuntu $VERSION_ID ($CODENAME), $ARCH, user $USER, VM network $VM_NETWORK on $DB_BRIDGE"
  sudo -n true 2>/dev/null || sudo -v   # `sudo -v` wants a terminal even if no password is needed
  # keep sudo alive for the run
  while true; do sudo -n true; sleep 50; kill -0 "$$" 2>/dev/null || exit; done 2>/dev/null &
}

install_tools() {
  step "Tools (uv, Node.js)"
  "${APT[@]}" update
  "${APT[@]}" install curl ca-certificates openssl iproute2 openssh-client tar python3
  load_user_path
  if ! command -v uv >/dev/null; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    load_user_path
  fi
  # Node.js is only needed to build the web app. Its build tool (Vite) wants Node.js
  # 20.19 or later, 22.12 or later, or anything newer.
  if ! command -v npm >/dev/null \
     || ! node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit((a == 20 && b >= 19) || (a == 22 && b >= 12) || a > 22 ? 0 : 1)' 2>/dev/null; then
    export NVM_DIR="$HOME/.nvm"
    if [[ ! -s $NVM_DIR/nvm.sh ]]; then
      curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/$NVM_VERSION/install.sh" | PROFILE="$HOME/.bashrc" bash
    fi
    set +u
    . "$NVM_DIR/nvm.sh"
    nvm install --lts --latest-npm
    nvm use --lts >/dev/null
    set -u
  fi
  echo "uv $(uv --version | awk '{print $2}'), Node.js $(node --version)"
  if ! command -v virsh >/dev/null; then
    warn "virsh is not installed, so the dashboard cannot show the VMs' screens (package libvirt-clients)"
  fi
}

build_server() {
  step "Server"
  # --locked: exactly the package versions recorded in uv.lock, on every machine.
  (cd "$SERVER_DIR" && uv sync --locked)
}

build_web() {
  step "Web app"
  (cd "$WEB_DIR" && npm ci --no-fund --no-audit && npm run build)
  [[ -s $WEB_DIR/dist/index.html ]] || die "the web app was not built (see above)"
}

ensure_db_login() {
  step "Database login for the monitor"
  local pw
  # Keep the password of an earlier run: it is part of the address in the settings file.
  pw=$(conf MONITOR_DB_URI | sed -n "s|^mongodb://$DB_LOGIN:\([^@]*\)@.*|\1|p")
  [[ -n $pw ]] || pw=$(openssl rand -hex 24)
  MON_LOGIN=$DB_LOGIN MON_PW=$pw MON_DB=$MONITOR_DB MON_ROLE=$WRITER_ROLE admin_msh '
    const admin = db.getSiblingDB("admin"), env = process.env;
    // What a VM may do in the monitor database: add and change, not read and not delete.
    const privileges = [{resource: {db: env.MON_DB, collection: ""}, actions: ["insert", "update"]}];
    if (admin.getRole(env.MON_ROLE)) admin.updateRole(env.MON_ROLE, {privileges, roles: []});
    else admin.createRole({role: env.MON_ROLE, privileges, roles: []});
    // The server reads the agents own records and owns the monitor database.
    const spec = {pwd: env.MON_PW, roles: [{role: "read", db: db.getName()}, {role: "readWrite", db: env.MON_DB},
                                           {role: "dbAdmin", db: env.MON_DB}]};
    if (admin.getUser(env.MON_LOGIN)) admin.updateUser(env.MON_LOGIN, spec); else admin.createUser({user: env.MON_LOGIN, ...spec});' >/dev/null \
    || die "could not create the monitor's database login; check with: ./setup-host-db.sh --check"
  DB_URI="mongodb://$DB_LOGIN:$pw@127.0.0.1:$DB_PORT/?authSource=admin&directConnection=true"
  echo "The login '$DB_LOGIN' reads the agents' records and owns the database '$MONITOR_DB'."
}

write_settings() {
  step "Settings ($MONITOR_ENV)"
  local secret tmp others
  secret=$(conf MONITOR_SESSION_SECRET)
  [[ -n $secret ]] || secret=$(openssl rand -hex 32)
  # Settings that somebody added by hand and that this script does not write.
  others=$({ grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$MONITOR_ENV" 2>/dev/null || true; } \
    | { grep -vE '^MONITOR_(DB_URI|PASSWORD_HASH|SESSION_SECRET|BIND|PORT|BLOCKED_NETS|LIBVIRT_URI|VM_DOMAINS|RETENTION_DAYS)=' || true; })
  install -d -m 0700 "$CONF_DIR"
  tmp=$(mktemp "$MONITOR_ENV.XXXXXX")   # mktemp creates it readable by this user only
  cat >"$tmp" <<EOF
# Written by agent-vm-setup (setup-host-monitor.sh). The next run rewrites this file. It
# keeps the values and any setting you add, but not comments. It holds secrets: keep it
# private.
MONITOR_DB_URI=$DB_URI
MONITOR_PASSWORD_HASH=$PASSWORD_HASH
MONITOR_SESSION_SECRET=$secret
MONITOR_BIND=$MONITOR_BIND
MONITOR_PORT=$MONITOR_PORT
MONITOR_BLOCKED_NETS=$VM_NETWORK
MONITOR_LIBVIRT_URI=$MONITOR_LIBVIRT_URI
MONITOR_VM_DOMAINS=$MONITOR_VM_DOMAINS
MONITOR_RETENTION_DAYS=$MONITOR_RETENTION_DAYS
EOF
  if [[ -n $others ]]; then printf '%s\n' "$others" >>"$tmp"; fi
  mv "$tmp" "$MONITOR_ENV"
  echo "Clients from $VM_NETWORK (the agent VMs) are refused."
}

install_service() {
  step "Service (agent-monitor)"
  local i
  # It runs as you: that is who may ask libvirt for the VMs' screens.
  sudo tee "$UNIT" >/dev/null <<EOF
# Written by agent-vm-setup (setup-host-monitor.sh). The next run overwrites changes.
[Unit]
Description=Agent monitor (dashboard for the agent VMs)
After=network-online.target mongod.service libvirtd.service
Wants=network-online.target

[Service]
User=$USER
Environment="MONITOR_ENV_FILE=$MONITOR_ENV"
WorkingDirectory=$SERVER_DIR
ExecStart="$SERVER_DIR/.venv/bin/python" -m agent_monitor
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable agent-monitor
  sudo systemctl restart agent-monitor
  for i in {1..20}; do
    if curl -fs -o /dev/null -m 3 "http://127.0.0.1:$MONITOR_PORT/api/me"; then echo "The server answers."; return 0; fi
    sleep 1
  done
  die "the server did not start; see 'journalctl -u agent-monitor'. Another program may already use port $MONITOR_PORT (MONITOR_PORT=... chooses another)."
}

open_firewall() {
  ufw_active || return 0
  step "ufw firewall"
  local net port deny=(deny in on "$DB_BRIDGE" to any port "$MONITOR_PORT" proto tcp)
  # Another port than last time: take this script's rules for the old one away.
  if [[ -n $PREVIOUS_PORT && $PREVIOUS_PORT != "$MONITOR_PORT" ]]; then
    port=$PREVIOUS_PORT
    sudo ufw delete deny in on "$DB_BRIDGE" to any port "$port" proto tcp >/dev/null 2>&1 || true
    for net in "${PRIVATE_NETS[@]}"; do
      sudo ufw delete allow from "$net" to any port "$port" proto tcp >/dev/null 2>&1 || true
    done
  fi
  # ufw takes the first rule that matches, and the VMs' network lies inside
  # 192.168.0.0/16, so the rule that keeps the VMs out goes to the top. It is taken out
  # first, because ufw leaves a rule that already exists where it is. Meanwhile the
  # server itself refuses the VMs, as it always does.
  sudo ufw delete "${deny[@]}" >/dev/null 2>&1 || true
  sudo ufw prepend "${deny[@]}" comment 'agent VMs must not reach the monitor' \
    || die "ufw did not take the rule that keeps the agent VMs out (see above). No port was opened."
  for net in "${PRIVATE_NETS[@]}"; do
    if [[ $MONITOR_BIND == 0.0.0.0 ]]; then
      sudo ufw allow from "$net" to any port "$MONITOR_PORT" proto tcp comment 'agent monitor, private networks only'
    else   # Tailscale only: nothing is opened, and what an earlier run opened is closed
      sudo ufw delete allow from "$net" to any port "$MONITOR_PORT" proto tcp >/dev/null 2>&1 || true
    fi
  done
}

setup_tailscale() {
  if ! command -v tailscale >/dev/null; then
    [[ $INSTALL_TAILSCALE == 1 ]] || return 0
    step "Tailscale"
    local base=https://pkgs.tailscale.com/stable/ubuntu suite=$CODENAME key=/etc/apt/keyrings/tailscale-archive-keyring.gpg
    if ! curl -fsIL "$base/dists/$suite/InRelease" >/dev/null 2>&1; then
      suite=$FALLBACK_CODENAME
      warn "Tailscale has no '$CODENAME' packages; using the ones built for '$FALLBACK_CODENAME'"
    fi
    sudo install -d -m 0755 /etc/apt/keyrings
    curl -fsSL "$base/$suite.noarmor.gpg" | sudo tee "$key" >/dev/null
    sudo chmod 0644 "$key"
    sudo tee /etc/apt/sources.list.d/tailscale.sources >/dev/null <<EOF
Types: deb
URIs: $base
Suites: $suite
Components: main
Architectures: $ARCH
Signed-By: $key
EOF
    "${APT[@]}" update
    "${APT[@]}" install tailscale
    sudo systemctl enable --now tailscaled
  else
    step "Tailscale"
  fi
  TAILSCALE_URL=$(tailscale_url)
  if [[ -z $TAILSCALE_URL ]]; then
    warn "Tailscale is installed, but this machine is not signed in. Run 'sudo tailscale up', then this script again."
    return 0
  fi
  # Serves $TAILSCALE_URL with a certificate and passes the requests on to the monitor.
  # If HTTPS is not enabled for the tailnet yet, the command waits for it; hence the limit.
  if sudo timeout 30 tailscale serve --bg "$MONITOR_PORT" >/dev/null 2>&1; then
    echo "Serving $TAILSCALE_URL inside your tailnet."
  else
    TAILSCALE_URL=""
    warn "Tailscale did not start serving the monitor. HTTPS certificates have to be enabled for your tailnet (admin console, DNS). Then run: sudo tailscale serve --bg $MONITOR_PORT"
  fi
}

final_notes() {
  if ((${#WARNINGS[@]})); then echo; echo "Warnings:"; printf '  - %s\n' "${WARNINGS[@]}"; fi
  cat <<EOF

${c_bold}Next:${c_off}
  - Install the collector in each VM (it needs its database login first):
      $0 --add-vm agent-vm1
  - Open one of the addresses above and sign in with the dashboard's password.
  - To change that password:  $0 --set-password
EOF
}

# --------------------------------------------------------------------------- main

main() {
  case ${1:-} in
    --check) run_check; exit ;;
    --add-vm) add_vm "${2:-}" "${3:-}"; exit ;;
    --set-password) set_password; exit ;;
    "") ;;
    -h|--help) sed -n '2,/^$/p' "$0"; exit ;;
    *) die "unknown option $1 (see --help)" ;;
  esac

  preflight
  choose_password
  install_tools
  build_server
  build_web
  ensure_db_login
  write_settings
  install_service
  open_firewall
  setup_tailscale
  run_check
  final_notes
}

main "$@"
