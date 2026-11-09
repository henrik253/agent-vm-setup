#!/usr/bin/env bash
# Run after setup-agent-vm.sh, as the VM's normal user. Never source the input .env.
set +x
set -euo pipefail
umask 077

export PATH="$HOME/.local/bin:$PATH"
export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
if [[ -s "$NVM_DIR/nvm.sh" ]]; then
  set +u
  . "$NVM_DIR/nvm.sh"
  set -u
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec python3 "$script_dir/scripts/setup_agent_auth.py" "$@"
