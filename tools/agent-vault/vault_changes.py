#!/usr/bin/env python3
"""agent-vault changes: what has the person changed in the vaults? Agents run it at the start of their work, and a watcher
wakes them with it.

  agent-vault changes              new since the last look, in ~/vault and ~/shared-vault; brings both folders up to date
                                   and remembers the place
  agent-vault changes --days 7     all of the person's changes of the last 7 days; remembers nothing
  agent-vault changes --wait 6900  waits (looks every minute) and ends as soon as there is something new

The person's changes are the commits whose author is not an agent (agents commit with "+agent" in their address). Text that
nobody committed is shown too, and may be the person's or an agent's that forgot: files changed in the folder on this machine
more than ten minutes ago, and commits by "unsaved text", which the memory tool makes before it changes such a file. "--wait"
remembers nothing, so that no change is lost when nobody reads its output: run the command without "--wait" afterwards.
A topic the person has closed (.closed-topics in the vault) is named by its number of files only, and a line or a section on it
in another note is left out.
Exit code: 0 = something new, 3 = nothing new, 1 = GitHub cannot be reached.
"""
from __future__ import annotations

import contextlib
import difflib
import fcntl
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

AGENT, UNSAVED = "+agent", "unsaved text"         # in an agent's address; the author of what nobody had committed (agent_vault.py)
LONGEST = 250                                  # lines of one change
OWN = Path(os.environ.get("AGENT_VAULT") or Path.home() / "vault")
SHARED = Path(os.environ.get("AGENT_SHARED_VAULT") or Path.home() / "shared-vault")


def open_rows(text: str, closed: list[str]) -> list[str]:
    """What may be shown of a note, as the memory tool has it (python3 -I does not look in this folder by itself)."""
    if "agent_vault" not in sys.modules:
        spec = importlib.util.spec_from_file_location("agent_vault", Path(__file__).with_name("agent_vault.py"))
        sys.modules["agent_vault"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules["agent_vault"])
    return sys.modules["agent_vault"].open_rows(text, closed)


class Changes:
    def __init__(self, root: Path, patience: int = 60):
        self.root, self.seen_file, self.patience = root, root / ".git" / "agents-have-seen", patience
        rows = []
        for one in (OWN, SHARED):                      # closed in one vault is closed in both
            try:
                rows += (one / ".closed-topics").read_text(errors="replace").splitlines()
            except OSError:
                pass
        self.closed = [row.strip().lower() for row in rows if row.strip() and not row.lstrip().startswith("#")]

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, errors="replace", timeout=self.patience, check=False,
                              env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        if done.returncode:
            raise RuntimeError(done.stderr.strip() or f"git {args[0]} failed")
        return done.stdout.rstrip()

    def shut(self, text: str) -> bool:
        return any(word in text.lower() for word in self.closed)

    def commits(self, *which: str) -> list[tuple[str, str, str, str]]:
        """[(id, when, who, message)] of everybody who is not an agent, oldest first."""
        text = self.git("log", "--reverse", "--no-merges", "--date=format:%a %b %d %H:%M", "--format=%H%x1f%ad%x1f%an%x1f%ae%x1f%s", *which)
        rows = [line.split("\x1f") for line in text.split("\n") if line]
        return [(sha, when, who, message) for sha, when, who, mail, message in rows if AGENT not in mail]

    def on_disk(self) -> list[str]:
        """Files changed in the folder without a commit, ten minutes ago or earlier (an agent commits at once)."""
        names = [line[3:].strip('"') for line in self.git("-c", "core.quotepath=off", "status", "--porcelain", "-uall").splitlines()]

        def old(path: Path) -> bool:
            return not path.exists() or time.time() - path.stat().st_mtime > 600
        return [name for name in names if not name.startswith((".obsidian/", ".trash/")) and old(self.root / name.split(" -> ")[-1])]

    def new(self) -> tuple[list, list]:
        self.git("fetch", "-q", "origin", "main")
        seen = self.seen_file.read_text().strip() if self.seen_file.exists() else ""
        try:
            self.git("cat-file", "-e", seen or "none")
        except RuntimeError:
            seen = self.git("rev-parse", "HEAD")
        return self.commits(f"{seen}..origin/main"), self.on_disk()

    def follow(self) -> None:
        """Bring the folder up to date without taking the person's changes for seen."""
        if not self.seen_file.exists():
            self.seen_file.write_text(self.git("rev-parse", "HEAD") + "\n")
        with contextlib.suppress(RuntimeError):    # commits of our own, or an unsaved change to the same note: the next save joins them
            self.merge("origin/main")

    def merge(self, what: str) -> None:
        """Not while a session is saving a note, which holds this lock: it would take out again what the merge brings."""
        with (self.root / ".git/agent-vault.lock").open("a") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("a session is saving a note") from None
            self.git("merge", "-q", "--ff-only", what)

    def text(self, where: str) -> str:
        try:
            return self.git("show", where)
        except RuntimeError:                       # the note is new, or gone
            return ""

    def files(self, sha: str) -> list[tuple[str, str]]:
        """[(name before, name after)] of a commit's files: they differ when the person has renamed a note."""
        words, found = self.git("show", "--format=", "--name-status", "-M", "-z", sha).split("\0"), []
        while len(words) > 1:
            kind, old = words.pop(0), words.pop(0)
            found.append((old, words.pop(0) if kind[:1] in ("R", "C") else old))
        return found

    def show(self, found: list, disk: list) -> None:
        for sha, when, who, message in found:
            print(f"== {self.root.name}, {when}, {who}: {'(a closed topic)' if self.shut(message) else message}  ({sha[:7]})")
            leave_out, parts, hidden = [f":(exclude,icase)*{word}*" for word in self.closed], [], []
            for old, new in self.files(sha) if self.closed else ():
                texts = (self.text(f"{sha}^:{old}"), self.text(f"{sha}:{new}")) if new.endswith(".md") else ("", "")
                was, now = (open_rows(text, self.closed) for text in texts)
                if self.shut(old) or self.shut(new):
                    hidden.append(new)
                elif [was, now] == [text.split("\n") for text in texts]:         # nothing in it is closed: git shows it below
                    continue
                else:
                    parts += [f"renamed: {old} -> {new}"] if old != new else []
                    parts += difflib.unified_diff(was, now, f"a/{old}", f"b/{new}", n=2, lineterm="")
                    hidden += [new] if was == now and texts[0] != texts[1] else []
                leave_out += [f":(exclude,literal){name}" for name in (old, new)]
            rows = [row for row in self.git("-c", "core.quotepath=off", "show", "--format=", "--stat=100", "-p", "-U2", "--no-color", sha, "--", ".", *leave_out).split("\n")
                    if not self.shut(row)] + parts
            print("\n".join(rows[:LONGEST]))
            if hidden:
                print(f"(Also changed: {len(hidden)} file(s) on a closed topic. Read them only when the person says so in words.)")
            if len(rows) > LONGEST:
                print(f"... {len(rows) - LONGEST} more lines: git -C {self.root} show {sha[:7]}")
            print()
        disk = [name for name in disk if not self.shut(name)]
        if disk:
            print("== Changed in the folder on this machine without a commit (the person in Obsidian, or an agent that forgot): " + ", ".join(disk))
            print(f"   Look with: git -C {self.root} diff; then commit it.\n")
        if any(who == UNSAVED for _, _, who, _ in found):
            print("A commit by \"unsaved text\" is the person's (written in Obsidian on this machine) or an agent's that forgot to commit: judge by the words.\n")
        words = [sha for sha, _, who, _ in found if who != UNSAVED]
        if words:
            print("The other commits are the person's words. Before you act on one, claim it (another agent may see it too):")
            print(f"  agent-db claim {self.root.name}:{words[-1][:7]}")
            print("Answer in the same note, in a line that starts with 🤖, and commit.")

    def catch_up(self) -> None:
        """Bring the folder up to date and remember what was shown."""
        head = self.git("rev-parse", "origin/main")
        if self.git("merge-base", "HEAD", head) == self.git("rev-parse", "HEAD"):
            try:
                self.merge(head)
            except RuntimeError as error:
                print(f"The folder {self.root} could not be brought up to date: {error}")
        else:
            print(f"{self.root} has commits that GitHub does not have: git -C {self.root} pull --rebase, then push.")
        self.seen_file.write_text(head + "\n")


def main(args: list[str]) -> int:
    if args and args[0] not in ("--days", "--wait") or args[1:2] and not args[1].isdigit() or len(args) == 1:
        print(__doc__, file=sys.stderr)
        return 1
    vaults = [Changes(root) for root in (OWN, SHARED) if (root / ".git").exists()]
    if not vaults:
        print("This VM has no vault yet.", file=sys.stderr)
        return 1
    if args[:1] == ["--wait"]:
        end = time.time() + int(args[1])
        while time.time() < end:
            for vault in vaults:
                try:
                    found, disk = vault.new()
                except (RuntimeError, subprocess.TimeoutExpired):
                    continue                       # no network for a moment: try again
                if found or disk:
                    print(f"New in {vault.root.name}: {len(found)} commits, {len(disk)} files without a commit. Now run: agent-vault changes")
                    return 0
            time.sleep(60)
        return 3
    code = 3
    for vault in vaults:
        try:
            if args[:1] == ["--days"]:
                vault.git("fetch", "-q", "origin", "main")
                found, disk = vault.commits(f"--since={int(args[1])} days ago", "origin/main"), vault.on_disk()
            else:
                found, disk = vault.new()
            vault.show(found, disk)
            if not args:
                vault.catch_up()
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            print(f"GitHub cannot be reached for {vault.root.name}, so new changes are not known: {str(error)[:200]}")
            code = 1 if code == 3 else code
            continue
        if found or disk:
            code = 0
        else:
            print(f"Nothing new from the person in {vault.root.name}.")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
