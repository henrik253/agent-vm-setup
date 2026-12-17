"""Which agents are running in this VM right now, read from /proc.

The session logs say what an agent did. Only the process list says whether it is still
there: a session whose process is gone has ended, however its log stopped.
"""

from __future__ import annotations

import os
from pathlib import Path

_RUNTIMES = ("node", "nodejs", "bun", "python", "python3")


def classify(argv: list[str], comm: str) -> str | None:
    """The agent a process belongs to, from its command line and its short name."""
    names = [os.path.basename(arg) for arg in argv[:3] if arg]
    first = names[0] if names else comm
    # `node /path/to/codex` or `python3 /path/to/hermes`: the script is what counts.
    if first.rstrip("0123456789.") in _RUNTIMES and len(names) > 1:
        first = names[1].removesuffix(".js").removesuffix(".py")
    for candidate in (first, comm):
        if candidate == "claude":
            return "claude-code"
        if candidate in ("codex", "hermes"):
            return candidate
        if candidate == "antigravity":
            # Electron starts a helper process per window, GPU and so on; one entry is enough.
            return None if any(arg.startswith("--type=") for arg in argv) else "antigravity"
    return None


def running_agents(proc: Path = Path("/proc")) -> list[dict] | None:
    """[{agent, pid, cwd}] for this user's agent processes.

    None where there is no /proc to read: "unknown" is not the same as "none running",
    and the monitor then judges by the logs alone.
    """
    found: dict[int, dict] = {}
    uid = os.getuid()
    try:
        entries = list(proc.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            argv = [part.decode(errors="replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
            comm = (entry / "comm").read_text().strip()
            agent = classify(argv, comm)
            if not agent:
                continue
            # /proc/PID/stat: "pid (comm) state ppid ..."; comm may itself contain ")".
            ppid = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            try:
                cwd = os.readlink(entry / "cwd")
            except OSError:
                cwd = None
        except (OSError, ValueError, IndexError):
            continue  # the process ended while we looked, or is not ours to read
        found[int(entry.name)] = {"agent": agent, "pid": int(entry.name), "ppid": ppid, "cwd": cwd}
    # A launcher and the program it starts are one agent: keep the outermost process.
    roots = [p for p in found.values() if found.get(p["ppid"], {}).get("agent") != p["agent"]]
    return [{"agent": p["agent"], "pid": p["pid"], "cwd": p["cwd"]} for p in sorted(roots, key=lambda p: p["pid"])]


def system_load(proc: Path = Path("/proc")) -> dict:
    """Load average and memory, where the platform offers them."""
    info: dict = {}
    try:
        info["load"] = [round(value, 2) for value in os.getloadavg()]
    except OSError:
        pass
    try:
        fields = {}
        for line in (proc / "meminfo").read_text().splitlines():
            name, _, rest = line.partition(":")
            fields[name] = int(rest.split()[0]) // 1024  # kB -> MB
        info["mem"] = {"total_mb": fields["MemTotal"], "available_mb": fields["MemAvailable"]}
    except (OSError, ValueError, IndexError, KeyError):
        pass
    return info
