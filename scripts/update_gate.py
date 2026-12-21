"""Per-user deployment barrier, shared by hooks and the VM installer."""

import fcntl
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path.home() / ".local/state/agent-updates"


@contextmanager
def locked():
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        file = ROOT / "gate.json"
        state = json.loads(file.read_text()) if file.exists() else {"active": {}}
        yield state
        temp = file.with_suffix(".tmp")
        temp.write_text(json.dumps(state))
        temp.replace(file)


def identity(pid):
    try:
        return (
            str(pid)
            + ":"
            + Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        )
    except (OSError, IndexError):
        return None


def hook(state, event):
    key = event["session_id"]
    name = event["hook_event_name"]
    pending = state.get("pending") if state.get("until", 0) > time.time() else None
    if name == "UserPromptSubmit":
        if pending:
            return 2
        state["active"][key] = identity(os.getppid())
        state.setdefault("idle", {}).pop(key, None)
    elif name in ("Stop", "SessionEnd"):
        state["active"].pop(key, None)
        if name == "Stop":
            state.setdefault("idle", {})[key] = identity(os.getppid())
        else:
            state.setdefault("idle", {}).pop(key, None)
        if pending:
            state.setdefault("approved", {})[key] = pending
    if pending and name == "PostToolUse":
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": name,
                        "additionalContext": f"Update {pending} pending. Finish and save current work. Completion acknowledges readiness.",
                    }
                }
            )
        )
    return 0


def install():
    for filename in (".claude/settings.json", ".codex/hooks.json"):
        file = Path.home() / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(file.read_text()) if file.exists() else {}
        hooks = data.setdefault("hooks", {})
        for name in ("UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"):
            entries = hooks.setdefault(name, [])
            command = 'exec python3 "$HOME/.local/state/agent-updates/update_gate.py"'
            item = {"hooks": [{"type": "command", "command": command}]}
            if item not in entries:
                entries.append(item)
        tmp = file.with_suffix(".update-tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.chmod(0o600)
        tmp.replace(file)


if __name__ == "__main__":
    if sys.argv[1:] == ["install"]:
        install()
    else:
        if sys.argv[1:] == ["job"]:
            with locked() as state:
                paused = bool(
                    state.get("pending") and state.get("until", 0) > time.time()
                )
            sys.exit(int(paused))
        event = json.load(sys.stdin)
        with locked() as state:
            code = hook(state, event)
        if code:
            print("Update pending. Retry after deployment.", file=sys.stderr)
        sys.exit(code)
