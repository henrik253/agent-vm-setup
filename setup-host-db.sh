#!/usr/bin/env bash
# setup-host-db.sh — shared MongoDB for the agent VMs. Runs on the HOST, not in a VM.
#
# The agents in all VMs write to this one database, so each can see what the others have
# already done. MongoDB listens on localhost and on the libvirt bridge the VMs sit on,
# nowhere else, and every VM signs in with a login of its own.
#
# Re-runnable: every step checks before acting.
#
# Usage (as your normal user, NOT root; it calls sudo itself):
#   ./setup-host-db.sh                  install and configure MongoDB, then the check
#   ./setup-host-db.sh --add-vm NAME [SSH_TARGET]
#                                       give VM NAME its own database login and install it
#                                       in the VM over SSH (SSH_TARGET defaults to NAME).
#                                       Run it again to renew the password.
#   ./setup-host-db.sh --check          service, listen addresses, logins, collections
#   ./setup-host-db.sh --shell [ARGS]   mongosh on the shared database, as admin
#
# Tunables (environment variables):
#   MONGO_VERSION=9.0     MongoDB release series
#   DB_BRIDGE=virbr0      host network interface on which the VMs reach the host;
#                         remembered after the first run
#   DB_CACHE_GB=0.5       MongoDB's cache; left alone it takes about half the host's RAM

set -euo pipefail

CONF=/etc/mongod.conf
KEYFILE=/etc/mongod.keyfile
MONGO_VERSION="${MONGO_VERSION:-9.0}"
# The bridge chosen at setup is noted in the configuration, so later calls need not repeat it.
DB_BRIDGE="${DB_BRIDGE:-$(sed -n 's/^# VM bridge: //p' "$CONF" 2>/dev/null || true)}"
DB_BRIDGE="${DB_BRIDGE:-virbr0}"
DB_CACHE_GB="${DB_CACHE_GB:-0.5}"
DB_PORT=27017
DB_NAME=agents
RS_NAME=agents
FALLBACK_CODENAME="noble"
ADMIN_ENV="$HOME/.config/agent-vm/host-db-admin.env"
MARK="# Written by agent-vm-setup (setup-host-db.sh). The next run overwrites changes."
LOCAL_URI="mongodb://127.0.0.1:$DB_PORT/$DB_NAME?directConnection=true&serverSelectionTimeoutMS=5000"
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

WARNINGS=()

c_bold=$'\e[1m'; c_green=$'\e[32m'; c_yellow=$'\e[33m'; c_red=$'\e[31m'; c_off=$'\e[0m'
step() { printf '\n%s==> %s%s\n' "$c_bold" "$*" "$c_off"; }
warn() { printf '%sWARN: %s%s\n' "$c_yellow" "$*" "$c_off"; WARNINGS+=("$*"); }
die()  { printf '%sERROR: %s%s\n' "$c_red" "$*" "$c_off" >&2; exit 1; }

# noninteractive: apt takes package defaults instead of stopping to ask. It is passed
# through `env` because Ubuntu 26.04's sudo (sudo-rs) ignores `sudo -E`.
APT=(sudo env DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

# --------------------------------------------------------------------------- helpers

bridge_ip() {  # prints nothing if the interface is missing or has no address
  { ip -4 -o addr show dev "$DB_BRIDGE" 2>/dev/null || true; } | awk '{sub(/\/.*/, "", $4); print $4; exit}'
}

need_bridge_ip() {
  BRIDGE_IP=$(bridge_ip)
  [[ -n $BRIDGE_IP ]] || die "the interface '$DB_BRIDGE' has no IPv4 address. The VMs reach the host over libvirt's network: start it with 'virsh net-start default' and 'virsh net-autostart default', or set DB_BRIDGE to the bridge your VMs use."
}

admin_pw() { sed -n 's/^MONGO_ADMIN_PW=//p' "$ADMIN_ENV" 2>/dev/null; }

# mongosh on this host's MongoDB. Passwords travel in the environment, never in the
# arguments, where `ps` would show them.
AUTH_JS='db.getSiblingDB("admin").auth("admin", process.env.MONGO_ADMIN_PW);'
msh() { mongosh "$LOCAL_URI" --quiet "$@" </dev/null; }                       # not signed in
admin_msh() { MONGO_ADMIN_PW=$(admin_pw) msh --eval "$AUTH_JS $1"; }          # admin_msh JAVASCRIPT

# --------------------------------------------------------------------------- check

run_check() {
  local fmt='  %-16s %s\n' ip state listen addr bad=""
  ip=$(bridge_ip)

  step "Shared database (MongoDB)"
  state=$(systemctl is-active mongod 2>/dev/null || true)
  if [[ $state == active ]]; then printf "$fmt" "mongod" "${c_green}running${c_off}, $(mongod --version | head -n1)"
  else printf "$fmt" "mongod" "${c_red}${state:-missing}${c_off}"; fi

  listen=$({ ss -Hltn "sport = :$DB_PORT" 2>/dev/null || true; } | awk '{print $4}' | sort -u)
  for addr in $listen; do
    if [[ $addr != "127.0.0.1:$DB_PORT" && $addr != "$ip:$DB_PORT" ]]; then bad+="$addr "; fi
  done
  if [[ -z $listen ]]; then
    printf "$fmt" "listening on" "${c_red}nothing${c_off}"
  elif [[ -n $bad ]]; then
    printf "$fmt" "listening on" "${c_red}EXPOSED beyond localhost and the VM bridge: $bad${c_off}"
  elif [[ -z $ip || " $(echo $listen) " != *" $ip:$DB_PORT "* ]]; then
    printf "$fmt" "listening on" "${c_red}$(echo $listen) — not on the VM bridge $DB_BRIDGE; the VMs cannot connect${c_off}"
  else
    printf "$fmt" "listening on" "${c_green}$(echo $listen) (localhost and the VM bridge only)${c_off}"
  fi

  if [[ $(msh --eval 'db.hello().isWritablePrimary' 2>/dev/null) == true ]]; then
    printf "$fmt" "writable" "${c_green}yes${c_off}"
  else
    printf "$fmt" "writable" "${c_red}no${c_off}"
  fi

  if [[ -n $(admin_pw) ]] && admin_msh '1' >/dev/null 2>&1; then
    printf "$fmt" "admin login" "works ($ADMIN_ENV)"
    printf "$fmt" "VM logins" "$(admin_msh 'db.getSiblingDB("admin").getUsers().users.map(u => u.user).filter(u => u != "admin" && !u.startsWith("_")).join(", ") || "none yet (--add-vm NAME)"')"
    printf "$fmt" "collections" "$(admin_msh 'db.getCollectionNames().map(c => c + " (" + db.getCollection(c).estimatedDocumentCount() + ")").join(", ") || "none yet"')"
  else
    printf "$fmt" "admin login" "${c_red}no working password in $ADMIN_ENV${c_off}"
  fi

  if command -v ufw >/dev/null && sudo ufw status | grep -q 'Status: active'; then
    if sudo ufw status | grep -qE "$DB_PORT/tcp on $DB_BRIDGE +ALLOW"; then printf "$fmt" "ufw" "allows the VMs on $DB_BRIDGE"
    else printf "$fmt" "ufw" "${c_red}active, without a rule for port $DB_PORT on $DB_BRIDGE${c_off}"; fi
  fi
}

# --------------------------------------------------------------------------- VM logins

add_vm() {
  local name=${1:-} target=${2:-${1:-}} rc=0 pw
  [[ $name =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ && $name != admin ]] \
    || die "usage: $0 --add-vm NAME [SSH_TARGET]   (NAME: letters, digits, '.', '_' and '-')"
  [[ -n $(admin_pw) ]] || die "MongoDB is not set up yet: run $0 without arguments first"
  [[ -f $SCRIPT_DIR/scripts/enroll-vm-db.sh ]] || die "scripts/enroll-vm-db.sh is missing next to this script"
  need_bridge_ip

  step "Database login for $name"
  # Reach the VM before touching its login, so a renewed password is never left undelivered.
  ssh "$target" 'command -v mongosh >/dev/null' || rc=$?
  case $rc in
    0) ;;
    255) die "cannot reach '$target' over SSH (README, \"Reach the VMs over SSH\")" ;;
    *) die "mongosh is missing in '$target'. Run setup-agent-vm.sh there first (after 'git pull', if that checkout is older)." ;;
  esac

  pw=$(openssl rand -hex 24)
  VM_USER=$name VM_PW=$pw admin_msh '
    const admin = db.getSiblingDB("admin"), user = process.env.VM_USER, old = admin.getUser(user);
    const own = {role: "readWrite", db: db.getName()};
    // updateUser replaces all roles. Keep what another script gave this login, such as
    // the role that setup-host-monitor.sh adds for the agent monitor.
    const kept = old ? old.roles.filter(r => r.role != own.role || r.db != own.db) : [];
    const spec = {pwd: process.env.VM_PW, roles: [own, ...kept]};
    if (old) admin.updateUser(user, spec); else admin.createUser({user, ...spec});' >/dev/null \
    || die "could not create the login; check with: $0 --check"

  printf 'AGENT_DB_URI=mongodb://%s:%s@%s:%s/%s?authSource=admin&directConnection=true\n' \
      "$name" "$pw" "$BRIDGE_IP" "$DB_PORT" "$DB_NAME" \
    | ssh "$target" 'umask 077; mkdir -p ~/.config/agent-vm && cat > ~/.config/agent-vm/db.env' \
    || die "the login was renewed but could not be stored in '$target'. Run this command again."
  ssh "$target" bash -s -- "$name" <"$SCRIPT_DIR/scripts/enroll-vm-db.sh" \
    || die "'$target' has the login but did not finish its setup (see above). Run this command again."
  echo "The agents in $name now use the shared database through the 'agent-db' command."
}

admin_shell() {
  [[ -n $(admin_pw) ]] || die "MongoDB is not set up yet: run $0 without arguments first"
  if (($# == 0)); then set -- --shell; fi
  MONGO_ADMIN_PW=$(admin_pw) exec mongosh "$LOCAL_URI" --quiet --eval "$AUTH_JS undefined" "$@"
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
  # Without AVX, mongod dies on start with "Illegal instruction".
  if [[ $ARCH == amd64 ]] && ! grep -qw avx /proc/cpuinfo; then
    die "this CPU has no AVX, which MongoDB needs (Intel Haswell or AMD Bulldozer, or later)"
  fi
  need_bridge_ip
  echo "Ubuntu $VERSION_ID ($CODENAME), $ARCH, user $USER, VM bridge $DB_BRIDGE ($BRIDGE_IP)"
  sudo -n true 2>/dev/null || sudo -v   # `sudo -v` wants a terminal even if no password is needed
  # keep sudo alive for the run
  while true; do sudo -n true; sleep 50; kill -0 "$$" 2>/dev/null || exit; done 2>/dev/null &
}

install_mongodb() {
  step "MongoDB $MONGO_VERSION"
  local base=https://repo.mongodb.org/apt/ubuntu major=${MONGO_VERSION%%.*} suite=$CODENAME key
  key=/etc/apt/keyrings/mongodb-server-$major.gpg
  "${APT[@]}" update
  "${APT[@]}" install curl gnupg ca-certificates openssl iproute2 openssh-client
  if ! curl -fsIL "$base/dists/$suite/mongodb-org/$MONGO_VERSION/Release" >/dev/null 2>&1; then
    suite=$FALLBACK_CODENAME
    warn "MongoDB $MONGO_VERSION has no '$CODENAME' packages; using the ones built for '$FALLBACK_CODENAME'"
  fi
  sudo install -d -m 0755 /etc/apt/keyrings
  curl -fsSL "https://pgp.mongodb.com/server-$major.asc" | gpg --dearmor | sudo tee "$key" >/dev/null
  sudo chmod 0644 "$key"
  sudo tee /etc/apt/sources.list.d/mongodb-org.sources >/dev/null <<EOF
Types: deb
URIs: $base
Suites: $suite/mongodb-org/$MONGO_VERSION
Components: multiverse
Architectures: $ARCH
Signed-By: $key
EOF
  "${APT[@]}" update
  "${APT[@]}" install mongodb-org-server mongodb-mongosh
}

configure_mongod() {
  step "Configuration ($CONF)"
  if ! sudo test -s "$KEYFILE"; then
    # MongoDB insists on a key file as soon as logins and a replica set are both on.
    openssl rand -base64 756 | sudo install -m 0400 -o mongodb -g mongodb /dev/stdin "$KEYFILE"
  fi

  local new changed=0 i
  new=$(mktemp)
  cat >"$new" <<EOF
$MARK
# VM bridge: $DB_BRIDGE
storage:
  dbPath: /var/lib/mongodb
  wiredTiger:
    engineConfig:
      cacheSizeGB: $DB_CACHE_GB
systemLog:
  destination: file
  logAppend: true
  path: /var/log/mongodb/mongod.log
net:
  port: $DB_PORT
  # localhost and the bridge the VMs sit on; never the LAN or the internet
  bindIp: 127.0.0.1,$BRIDGE_IP
processManagement:
  timeZoneInfo: /usr/share/zoneinfo
security:
  authorization: enabled
  keyFile: $KEYFILE
# A replica set with this one member: that is what makes multi-document transactions work.
replication:
  replSetName: $RS_NAME
  oplogSizeMB: 990
EOF
  if ! sudo cmp -s "$new" "$CONF"; then
    if sudo test -e "$CONF" && ! sudo grep -qxF "$MARK" "$CONF" && ! sudo test -e "$CONF.orig"; then
      sudo cp -p "$CONF" "$CONF.orig"
      echo "Kept the previous configuration as $CONF.orig"
    fi
    sudo install -m 0644 "$new" "$CONF"
    changed=1
  fi
  rm -f "$new"

  # mongod can only listen on the bridge address once libvirt has created the bridge.
  # At boot it may start first; it then fails and is started again until the bridge is up.
  sudo install -d -m 0755 /etc/systemd/system/mongod.service.d
  sudo tee /etc/systemd/system/mongod.service.d/agent-vm.conf >/dev/null <<'EOF'
[Unit]
After=libvirtd.service virtnetworkd.service
StartLimitIntervalSec=0

[Service]
Restart=on-failure
RestartSec=5
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable mongod
  if [[ $changed == 1 ]] || ! systemctl is-active --quiet mongod; then sudo systemctl restart mongod; fi

  for i in {1..20}; do
    if msh --eval 'db.hello().ok' >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  die "mongod did not start; see 'journalctl -u mongod' and /var/log/mongodb/mongod.log"
}

ensure_replset() {
  step "Replica set"
  local i
  if [[ $(msh --eval 'db.hello().setName || ""') != "$RS_NAME" ]]; then
    # The member is named by its localhost address, which exists even while the bridge
    # is down. That is why every connection string says directConnection=true.
    msh --eval "rs.initiate({_id: '$RS_NAME', members: [{_id: 0, host: '127.0.0.1:$DB_PORT'}]}).ok" >/dev/null \
      || die "could not initiate the replica set; see /var/log/mongodb/mongod.log"
  fi
  for i in {1..30}; do
    if [[ $(msh --eval 'db.hello().isWritablePrimary') == true ]]; then echo "Writable."; return 0; fi
    sleep 1
  done
  die "MongoDB did not become writable; see /var/log/mongodb/mongod.log"
}

ensure_admin() {
  step "Admin login"
  if [[ -n $(admin_pw) ]] && admin_msh '1' >/dev/null 2>&1; then
    echo "The admin login in $ADMIN_ENV works."
  else
    # No working login. As long as MongoDB has no users at all, it lets a connection
    # from localhost create the first one.
    if [[ -z $(admin_pw) ]]; then
      install -d -m 0700 "$(dirname "$ADMIN_ENV")"
      (umask 077; printf 'MONGO_ADMIN_PW=%s\n' "$(openssl rand -hex 24)" >"$ADMIN_ENV")
    fi
    MONGO_ADMIN_PW=$(admin_pw) msh --eval 'db.getSiblingDB("admin").createUser({user: "admin", pwd: process.env.MONGO_ADMIN_PW, roles: ["root"]}).ok' >/dev/null 2>&1 \
      || die "this MongoDB already has users, and $ADMIN_ENV holds no working password. Put the password of a user named 'admin' with the root role there, as MONGO_ADMIN_PW=..."
    echo "Created the admin login. Its password is in $ADMIN_ENV — keep that file."
  fi
  # The work log is read newest first.
  admin_msh 'db.worklog.createIndex({ts: -1})' >/dev/null
}

open_firewall() {
  command -v ufw >/dev/null && sudo ufw status | grep -q 'Status: active' || return 0
  step "ufw firewall"
  sudo ufw allow in on "$DB_BRIDGE" to any port "$DB_PORT" proto tcp comment 'agent VMs to the shared MongoDB'
}

final_notes() {
  if ((${#WARNINGS[@]})); then echo; echo "Warnings:"; printf '  - %s\n' "${WARNINGS[@]}"; fi
  cat <<EOF

${c_bold}Next:${c_off}
  - Give each VM its login (the VM must have run setup-agent-vm.sh):
      $0 --add-vm agent-vm1
  - Look at what the agents wrote:  $0 --shell
EOF
}

# --------------------------------------------------------------------------- main

main() {
  case ${1:-} in
    --check) run_check; exit ;;
    --add-vm) add_vm "${2:-}" "${3:-}"; exit ;;
    --shell) shift; admin_shell "$@" ;;
    "") ;;
    -h|--help) sed -n '2,/^$/p' "$0"; exit ;;
    *) die "unknown option $1 (see --help)" ;;
  esac

  preflight
  install_mongodb
  configure_mongod
  ensure_replset
  ensure_admin
  open_firewall
  run_check
  final_notes
}

main "$@"
