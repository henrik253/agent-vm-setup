"""What this VM has set up for its agents: their extra tools and the scheduled jobs.

The collector sends it with its heartbeat; the monitor's Tools and Jobs pages compare it
with the catalogs in the repo (tools/registry.json, jobs/registry.json). Only names,
states and times leave the VM, never a tool's settings or a job's output.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from datetime import datetime, timezone
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
TIMER_FIELDS = ("ActiveState", "NextElapseUSecRealtime", "LastTriggerUSec")
SERVICE_FIELDS = ("ActiveState", "Result", "ExecMainStatus", "ExecMainStartTimestamp", "ExecMainExitTimestamp")


def _names(values) -> list[str]:
    return sorted(name for name in values if isinstance(name, str) and NAME.match(name))


def installed_tools(home: Path) -> dict:
    """{"claude-code": [MCP servers], "codex": [MCP servers], "commands": [agent-* commands]}"""
    tools: dict[str, list[str]] = {}
    try:
        servers = json.loads((home / ".claude.json").read_text()).get("mcpServers") or {}
        tools["claude-code"] = _names(servers)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        servers = tomllib.loads((home / ".codex/config.toml").read_text()).get("mcp_servers") or {}
        tools["codex"] = _names(servers)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        tools["commands"] = _names(path.name for path in (home / ".local/bin").iterdir()
                                   if path.name.startswith("agent-") and path.is_file())
    except OSError:
        pass
    return tools


def _unix(value: str) -> datetime | None:
    """systemd's "@1734465012" (with --timestamp=unix) as a time; None for "never"."""
    if value.startswith("@") and value[1:].isdigit() and int(value[1:]) > 0:
        return datetime.fromtimestamp(int(value[1:]), tz=timezone.utc)
    return None


def _show(unit: str, fields, run) -> dict:
    try:
        result = run(["systemctl", "--user", "show", "--timestamp=unix", unit,
                      *(f"--property={field}" for field in fields)],
                     capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    values = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


def scheduled_jobs(home: Path, run=subprocess.run) -> list[dict]:
    """The jobs setup-agent-vm.sh installed here, with their timer's and last run's state."""
    jobs = []
    try:
        files = sorted((home / ".config/agent-jobs").glob("*.json"))
    except OSError:
        return jobs
    for path in files:
        name = path.stem
        if not NAME.match(name):
            continue
        timer = _show(f"agent-job-{name}.timer", TIMER_FIELDS, run)
        service = _show(f"agent-job-{name}.service", SERVICE_FIELDS, run)
        status = service.get("ExecMainStatus")
        jobs.append({
            "name": name,
            "scheduled": timer.get("ActiveState") == "active",
            "next_run": _unix(timer.get("NextElapseUSecRealtime", "")),
            "last_run": _unix(service.get("ExecMainStartTimestamp", "")) or _unix(timer.get("LastTriggerUSec", "")),
            "last_end": _unix(service.get("ExecMainExitTimestamp", "")),
            "running": service.get("ActiveState") in ("activating", "active"),
            "last_result": service.get("Result") or None,
            "exit_status": int(status) if status and status.isdigit() else None,
        })
    return jobs


def inventory(home: Path, run=subprocess.run) -> dict:
    return {"tools": installed_tools(home), "jobs": scheduled_jobs(home, run)}
