"""The catalogs in the repo: the agents' extra tools and the scheduled jobs.

tools/registry.json and jobs/registry.json are what setup-agent-vm.sh installs from. The
server reads them on every request (they are small), so an edit shows without a restart,
and compares them with what each VM's collector reports it has.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

SHELL_TOOLS = ("Bash", "shell", "exec_command", "local_shell", "container.exec")


class CatalogError(Exception):
    pass


def _read(path: Path, key: str) -> list[dict]:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise CatalogError(f"{path} is missing") from None
    except (OSError, ValueError) as error:
        raise CatalogError(f"{path} cannot be read: {error}") from None
    entries = data.get(key) if isinstance(data, dict) else None
    if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("name"), str) for e in entries):
        raise CatalogError(f"{path}: expected {{\"{key}\": [{{\"name\": ...}}, ...]}}")
    return entries


def tools(repo_dir: Path) -> list[dict]:
    return _read(repo_dir / "tools" / "registry.json", "tools")


def jobs(repo_dir: Path) -> list[dict]:
    return _read(repo_dir / "jobs" / "registry.json", "jobs")


def call_filter(tool: dict) -> dict:
    """A query on the monitor's events that finds the agents' calls of this tool.

    An MCP tool shows up under its server's name: Claude Code writes mcp__NAME__TOOL,
    other agents NAME__TOOL or NAME.TOOL. A command shows up inside a shell call.
    """
    name = re.escape(tool["name"])
    if tool.get("kind") == "command":
        return {"tool.name": {"$in": list(SHELL_TOOLS)},
                "tool.input": {"$regex": rf"(^|[\s;&|()'\"/]){name}($|[\s;&|()'\"])"}}
    return {"tool.name": {"$regex": rf"^(mcp__)?{name}(__|\.|/)"}}


def installed_on(tool: dict, reported: dict) -> list[str]:
    """Who in a VM has this tool, from the collector's report.

    Agent names for a tool in their sessions; "command" for an installed command; "jobs"
    for a jobs-only tool whose launcher is there. An agent name next to "jobs" means the
    tool is open to that agent's sessions, which it must not be.
    """
    commands = reported.get("commands") or []
    if tool.get("kind") == "command":
        return ["command"] if tool["name"] in commands else []
    agents = [agent for agent, names in reported.items() if agent != "commands" and tool["name"] in (names or [])]
    if tool.get("scope") == "jobs" and tool.get("command") in commands:
        agents.append("jobs")
    return agents


def job_cwd(name: str) -> dict:
    """The sessions of a job's runs: the runner starts each one in ~/agent-jobs/NAME."""
    return {"$regex": rf"/agent-jobs/{re.escape(name)}$"}
