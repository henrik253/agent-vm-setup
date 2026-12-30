#!/usr/bin/env python3
"""agent-vault start: how things stand, for an agent whose session begins or whose long chat was just summarized. Some 2,000
characters: what the person has written into the notes, what was done last on all VMs, and which notes changed last.

  agent-vault start             print it; it only looks: agent-vault changes still shows the person's changes afterwards
  agent-vault start --hook      the same as Claude Code's start hook runs it: silent in a scheduled job, and never an error
  agent-vault start --install   put that hook into ~/.claude/settings.json (setup-agent-vm.sh does it)

A rule in words was not enough: of 135 times that a long chat began or went on after a summary, it opened no start page in 76.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

PATIENCE = 8                      # seconds for GitHub and for the database; a session does not wait longer
ENTRIES, NOTES = 5, 6
COMMAND = 'exec "$HOME/.local/bin/agent-vault" start --hook'


def load(name: str):
    """Another file of this tool (python3 -I does not look in this folder by itself)."""
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def short(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + " …"


def written(root: Path) -> str:
    """One line about what the person has changed in this vault since an agent last ran agent-vault changes."""
    vault = load("vault_changes").Changes(root, PATIENCE)
    try:
        found, disk = vault.new()
        vault.follow()
    except (RuntimeError, OSError, subprocess.TimeoutExpired):       # silence would say: nothing new
        return f"GitHub did not answer, so nobody knows whether the person has written into ~/{root.name}: try `agent-vault changes` later."
    disk = [name for name in disk if not vault.shut(name)]
    if not found and not disk:
        return ""
    last = f', the last on {found[-1][1]}: "{"(a closed topic)" if vault.shut(found[-1][3]) else short(found[-1][3], 80)}"' if found else ""
    parts = ([f"{len(found)} commit{'s' * (len(found) > 1)}{last}"] if found else []) + ([f"{len(disk)} files without a commit"] if disk else [])
    return f"The person has written into ~/{root.name} since the last look ({'; '.join(parts)}). `agent-vault changes` shows it."


def unsaved(root: Path) -> str:
    """One line about commits that only this machine has."""
    lacks = load("agent_vault").Vault(root)._not_pushed()
    if not lacks:
        return ""
    what = "has no copy on GitHub" if lacks == [load("agent_vault").NO_COPY] else f"has {len(lacks)} commit{'s' * (len(lacks) > 1)} that GitHub lacks (git pull --rebase, then push)"
    return f"~/{root.name} {what}: the only copy is on this machine."


def done(closed) -> list[str] | None:
    """The last entries of the shared worklog, without the routine ones; None when the database does not answer."""
    command = Path.home() / ".local/bin/agent-db"
    try:
        text = subprocess.run([str(command), "log"], capture_output=True, text=True, timeout=PATIENCE, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [f"- {short(line, 190)}" for line in text.splitlines() if not any(word in line.lower() for word in closed)][:ENTRIES]


def changed(vault) -> list[str]:
    """The notes whose text changed last, with what they answer."""
    kinds = load("agent_vault").FOLDERS
    notes = [note for note in vault.listing() if note[0].split("/")[0] in kinds and note[2]]
    notes.sort(key=lambda note: (note[2], (vault.root / note[0]).stat().st_mtime), reverse=True)
    return [f"- {note} ({updated}): {short(summary, 130)}" for note, summary, updated in notes[:NOTES]]


def page() -> str:
    vault = load("agent_vault").Vault()
    if not vault.root.is_dir():
        return ""
    roots = [root for root in (vault.root, vault.shared_root) if (root / ".git").exists()]
    with ThreadPoolExecutor(4) as pool:                    # GitHub twice and the database, at the same time
        news, log = [pool.submit(written, root) for root in roots], pool.submit(done, vault.closed())
        news, log = [line for line in (one.result() for one in news) if line], log.result()
    parts = [f"How things stand in the memory of this VM, {datetime.now():%B %d, %H:%M}."] + news + list(filter(None, map(unsaved, roots)))
    if log is None and (Path.home() / ".config/agent-vm/db.env").exists():
        parts.append("The shared database did not answer: what was done last is not shown here (`agent-db log`).")
    elif log:
        parts.append("Done last, on all VMs (`agent-db log WORDS` finds a topic):\n" + "\n".join(log))
    notes = changed(vault)
    if notes:
        parts.append("Notes that changed last in ~/vault. The note on a topic says at its top where things stand:\n" + "\n".join(notes))
    parts.append("Everything else: `agent-vault find WORDS`, before you work on a topic and before you ask the person.")
    return "\n\n".join(parts)


def install(file: Path) -> None:
    """Our entry among the start hooks; every other one stays."""
    file = file.resolve()                                  # a symlinked file stays one
    data = json.loads(file.read_text()) if file.exists() else {}
    entries = data.setdefault("hooks", {}).setdefault("SessionStart", [])
    others = [entry for entry in entries if not any("agent-vault" in hook.get("command", "") for hook in entry.get("hooks", []))]
    new = others + [{"hooks": [{"type": "command", "command": COMMAND, "timeout": 3 * PATIENCE}]}]
    if new == entries:
        return
    data["hooks"]["SessionStart"] = new
    file.parent.mkdir(parents=True, exist_ok=True)
    temp = file.with_name(file.name + ".agent-vault-tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    temp.chmod(file.stat().st_mode & 0o777 if file.exists() else 0o600)
    temp.replace(file)


def main(args: list[str]) -> int:
    if args == ["--install"]:
        install(Path.home() / ".claude/settings.json")
        return 0
    if args == ["--hook"]:
        try:
            event = json.loads(sys.stdin.read() or "{}")
            if Path.home() / "agent-jobs" not in Path(event.get("cwd") or os.getcwd()).parents:
                print(page())
        except Exception:                                  # whatever it is, the session starts without the page
            pass
        return 0
    if args:
        print(__doc__, file=sys.stderr)
        return 1
    print(page() or "This VM has no vault yet.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
