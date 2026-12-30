#!/usr/bin/env python3
"""agent-vault said: what have the person and the main chat said to each other? Read from this VM's own Claude Code session
files, because a long chat gets summarized, and a wish or a promise can get lost on the way.

  agent-vault said                           the last 24 hours, both sides
  agent-vault said --hours 48 --only person
  agent-vault said --promises                only what an agent promised, asked or dated (for the evening routine)
  agent-vault said --days 30 --all-chats --find WORDS   the messages in which all these words stand
  agent-vault said --file SESSION.jsonl      another session file

Only words: no output of tools, no thinking, no automatic notices. Times are those of this machine. Lines that name a topic
the person has closed (.closed-topics in the vault) are left out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from itertools import islice
from pathlib import Path

SESSIONS = Path.home() / ".claude/projects" / str(Path.home() / "workspace").replace("/", "-")   # Claude Code's folder for ~/workspace
VAULT = Path(os.environ.get("AGENT_VAULT") or Path.home() / "vault")
NOT_WORDS = re.compile(r"\s*(<|\[Image|\[SYSTEM|\[Request|Tool loaded|This session is being continued|Base directory for this skill|Caveat:|# )")
PROMISE = re.compile(r"\?\s*$|\b(I['’]?ll|I will|I am going to|you['’]?ll get|you get|next|tomorrow|tonight|later|soon|until|before|after that|remind\w*"
                     r"|promis\w*|wait(s|ing)?|open|not yet|still|(Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day)\b"
                     r"|\b(January|February|March|April|May|June|July|August|September|October|November|December) \d", re.I)


def stamp(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def recent(path: Path, since: dt.datetime):
    """The last lines of a file that can have hundreds of megabytes: look back from its end in doubling steps until a line is
    older than since, then give the lines from there one by one. A VM has little memory."""
    size, part = path.stat().st_size, 1 << 25
    with path.open("rb") as file:
        while True:
            start = max(0, size - part)
            file.seek(start)
            if start:
                file.readline()                # the rest of a line that was cut
            here = file.tell()
            first = next((m[1].decode() for line in islice(file, 200) if (m := re.search(rb'"timestamp":"(\d{4}-\d\d-\d\dT[\d:.]+Z)"', line))), None)
            if not start or (first and stamp(first) < since):
                break
            part *= 2
        file.seek(here)
        yield from file


def texts(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    return [block.get("text", "") for block in content or [] if isinstance(block, dict) and block.get("type") == "text"]


def talk(lines, since: dt.datetime) -> list[tuple[dt.datetime, str, str]]:
    """[(time, who, text)], each text once."""
    out, seen = [], set()
    for raw in lines:
        if b'"timestamp"' not in raw:
            continue
        try:
            entry = json.loads(raw)
            when = stamp(entry["timestamp"])
        except (ValueError, KeyError, TypeError):
            continue
        extra = entry.get("attachment") or {}
        if when < since or entry.get("isSidechain") or entry.get("isCompactSummary") or entry.get("isMeta"):
            continue
        if entry.get("type") in ("user", "assistant"):
            who, found = ("person" if entry["type"] == "user" else "agent"), texts((entry.get("message") or {}).get("content"))
        elif extra.get("type") == "queued_command":      # what the person wrote while the agent was working
            who, found = "person", texts(extra.get("prompt"))
        else:
            continue
        for text in map(str.strip, found):
            if not text or (who == "person" and NOT_WORDS.match(text)) or (who, text[:200]) in seen:
                continue
            seen.add((who, text[:200]))
            out.append((when.astimezone(), who, text))
    return sorted(out, key=lambda row: row[0])


def closed_words() -> list[str]:
    try:
        rows = (VAULT / ".closed-topics").read_text(errors="replace").splitlines()
    except OSError:
        return []
    return [row.strip().lower() for row in rows if row.strip() and not row.lstrip().startswith("#")]


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-vault said", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--days", type=float)
    parser.add_argument("--only", choices=["person", "agent"])
    parser.add_argument("--promises", action="store_true")
    parser.add_argument("--find", nargs="+", metavar="WORDS")
    parser.add_argument("--all-chats", action="store_true", help="every main chat of this VM, not only the one that calls")
    parser.add_argument("--file", type=Path)
    a = parser.parse_args(args)
    own = SESSIONS / f"{os.environ.get('CLAUDE_CODE_SESSION_ID', '')}.jsonl"      # the chat that calls this: more than one can be open
    chats = sorted(SESSIONS.glob("*.jsonl"), key=lambda file: file.stat().st_mtime)
    files = [a.file] if a.file else chats if a.all_chats else [own] if own.is_file() else chats[-1:]
    if not files:
        print(f"No session file in {SESSIONS}", file=sys.stderr)
        return 1
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=a.days * 24 if a.days else a.hours)
    closed, wanted, shown = closed_words(), [word.lower() for word in a.find or []], 0
    rows = [row for file in files if file.stat().st_mtime >= since.timestamp() for row in talk(recent(file, since), since)]
    for when, who, text in sorted(rows, key=lambda row: row[0]):
        if a.only and who != a.only or not all(word in text.lower() for word in wanted):
            continue
        text = "\n".join(line for line in text.split("\n") if not any(word in line.lower() for word in closed)).strip()
        if a.promises and who == "agent":
            parts = [part.strip() for part in re.split(r"(?<=[.!?:])\s+|\n+", text)]
            text = "\n".join(f"  {part}" for part in parts if len(part) > 12 and PROMISE.search(part))
        if text:
            shown += 1
            print(f"\n== {when:%a %b %d %H:%M} {who}\n{text}")
    return 0 if shown else 3


if __name__ == "__main__":
    sys.exit(main())
