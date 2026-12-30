#!/usr/bin/env python3
"""agent-vault said: what have the person and the main chat said to each other? Read from this VM's own Claude Code session
files, because a long chat gets summarized, and a wish or a promise can get lost on the way.

  agent-vault said                           the last 24 hours, both sides
  agent-vault said --hours 48 --only person
  agent-vault said --promises                only what an agent promised, asked or dated (for the evening routine)
  agent-vault said --days 90 --all-chats --find WORDS   the messages in which all these words stand
  agent-vault said --file SESSION.jsonl      another session file
  agent-vault said --keep                    add what is new to this machine's own record (the nightly care does it)

Only words: no output of tools, no thinking, no automatic notices. Times are those of this machine. Lines that name a topic
the person has closed (.closed-topics in either vault) are left out.

Claude Code deletes its session files after 30 days. The record in ~/.local/state/agent-vault/said keeps the words, one small
file a month, readable for this user only and never sent anywhere; --all-chats looks there too. Not in it: lines that seem to
give a password or a key, and what goes beyond the first 4000 characters of a message (that is pasted text). The chats are those
begun in the home folder or a folder below it; not the scheduled jobs, nor a folder named after a closed topic.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import importlib.util
import json
import os
import re
import sys
from collections import defaultdict
from itertools import islice
from pathlib import Path

SESSIONS = Path.home() / ".claude/projects"      # in it Claude Code has a folder for each folder a chat was begun in
VAULT = Path(os.environ.get("AGENT_VAULT") or Path.home() / "vault")
SHARED = Path(os.environ.get("AGENT_SHARED_VAULT") or Path.home() / "shared-vault")
KEPT = Path.home() / ".local/state/agent-vault/said"
KEPT_LENGTH = 4000                        # characters of one message in the record
_PASSWORD = r"(?:pass(?:word|wort|code|phrase)|kennwort|pwd?|pin)"
SECRET = re.compile(rf"\b(?:{_PASSWORD}|secret|api[ _-]?key|token)\b[^\n]{{0,30}}?(?::|=|\b(?:is|ist|lautet)\b)"
                    rf"|\b(?!pin\b){_PASSWORD}\b\W{{1,20}}\S{{0,80}}\d|\bpin\W{{1,20}}\d{{4}}|^\W*(?:\w+\W+)?{_PASSWORD}\W*$", re.I)      # "pw X1y2", and the word alone on its line
NEXT_LINE = re.compile(rf"[:=]\s*$|\b{_PASSWORD}(?:\s+(?:is|ist|lautet))?[^\w?]*$", re.I)      # such a line ends before the secret: it comes below
# Every repetition has an upper limit: a pasted line can be very long.
_ADDRESS = r"\S{1,80}@[\w-]{1,60}(?:\.[\w-]{1,60}){1,5}"
_ODD_WORD = r"(?=\S*[\d!$%&?#*+=])\S{6,}"            # no plain word: it has a digit or a sign in it
ADDRESS = re.compile(rf"\W{{0,20}}{_ADDRESS}\W{{0,20}}")
ODD_WORD = re.compile(rf"\s*{_ODD_WORD}\s*")
LOGIN = re.compile(rf"^\W{{0,20}}(?:[\w -]{{1,40}}:\s{{0,5}})?{_ADDRESS}[\s:/|,;]{{1,20}}{_ODD_WORD}\s*$"      # a mail address and such a word
                   r"|^\s*(?=\S*[a-z])(?=\S*[A-Z])(?=\S*\d)[^\s/\\.:]{8,64}\s*$")      # or a word of all kinds of signs alone on its line
AGAIN = dt.timedelta(minutes=10)          # the same text within this time is one message that the file holds twice
NOT_WORDS = re.compile(r"\s*(<|\[Image:|\[SYSTEM|\[Request|Tool loaded|This session is being continued|Base directory for this skill|Caveat:)")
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
    """[(time, who, text)], each message once."""
    out, seen = [], {}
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
            last = seen.get((who, text))
            if not text or (who == "person" and NOT_WORDS.match(text)) or last and abs(when - last) < AGAIN:
                continue
            seen[who, text] = when
            out.append((when.astimezone(), who, text))
    return sorted(out, key=lambda row: row[0])


def closed_words() -> list[str]:
    """What the person has closed in either vault."""
    rows = []
    for vault in (VAULT, SHARED):
        try:
            rows += (vault / ".closed-topics").read_text(errors="replace").splitlines()
        except OSError:
            pass
    return [row.strip().lower() for row in rows if row.strip() and not row.lstrip().startswith("#")]


def open_lines(text: str, closed: list[str]) -> str:
    return "\n".join(line for line in text.split("\n") if not any(word in line.lower() for word in closed)).strip()


def without_secrets(text: str, known: re.Pattern) -> str:
    """The text without the lines that seem to give a password or a key, and without the line after one that ends before the
    secret itself; also without the odd word under a mail address."""
    lines, follows, address = [], False, False
    for line in text.split("\n"):
        named = bool(SECRET.search(line) or LOGIN.search(line) or address and ODD_WORD.fullmatch(line))
        address = bool(ADDRESS.fullmatch(line)) or address and not line.strip()
        lines.append("(a line about a secret, left out)" if named or known.search(line) or follows and line.strip() else line)
        follows = named and bool(NEXT_LINE.search(line)) or follows and not line.strip()
    return "\n".join(lines)


def sessions() -> list[Path]:
    """The files of the chats begun in the home folder or below it, the last one at the end."""
    plain = lambda name: re.sub(r"[^a-z0-9]", "-", name.lower())  # noqa: E731
    closed = [plain(word) for word in closed_words()]
    files = [file for file in SESSIONS.glob("*/*.jsonl") if plain(file.parent.name).startswith(plain(str(Path.home())))
             and "-agent-jobs-" not in file.parent.name and not any(word in plain(file.parent.name) for word in closed)]
    return sorted(files, key=lambda file: file.stat().st_mtime)


def keep() -> int:
    """Adds what was said since the last time to the record; gives the number of messages."""
    now, mark, months = dt.datetime.now(dt.timezone.utc), KEPT / "until", defaultdict(list)
    try:
        since = stamp(mark.read_text().strip())
    except (OSError, ValueError):
        since = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
    spec = importlib.util.spec_from_file_location("agent_vault", Path(__file__).with_name("agent_vault.py"))
    tool, closed = importlib.util.module_from_spec(spec), closed_words()
    spec.loader.exec_module(tool)
    for file in sessions():
        if file.stat().st_mtime < since.timestamp():
            continue
        for when, who, text in talk(recent(file, since), since):
            text = without_secrets(open_lines(text, closed)[:KEPT_LENGTH], tool._SECRETS)
            if text and when < now:
                months[f"{when:%Y-%m}"].append({"timestamp": when.isoformat(), "who": who, "chat": file.stem, "text": text})
    KEPT.mkdir(parents=True, exist_ok=True, mode=0o700)
    for month, rows in months.items():
        with os.fdopen(os.open(KEPT / f"{month}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a", encoding="utf-8") as file:
            file.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in sorted(rows, key=lambda row: row["timestamp"]))
    mark.write_text(now.isoformat() + "\n")
    return sum(map(len, months.values()))


def kept(since: dt.datetime) -> list[tuple[dt.datetime, str, str]]:
    rows = []
    for file in sorted(KEPT.glob("*.jsonl")):
        if file.stem >= f"{since.astimezone():%Y-%m}":
            for line in file.read_text(encoding="utf-8", errors="replace").split("\n"):
                with contextlib.suppress(ValueError, KeyError, TypeError):      # an empty line, or one a full disk cut off
                    entry = json.loads(line)
                    rows.append((stamp(entry["timestamp"]), entry["who"], entry["text"]))
    return [row for row in rows if row[0] >= since]


def main(args: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-vault said", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--days", type=float)
    parser.add_argument("--only", choices=["person", "agent"])
    parser.add_argument("--promises", action="store_true")
    parser.add_argument("--find", nargs="+", metavar="WORDS")
    parser.add_argument("--all-chats", action="store_true", help="every main chat of this VM, not only the one that calls")
    parser.add_argument("--file", type=Path)
    parser.add_argument("--keep", action="store_true")
    a = parser.parse_args(args)
    if a.keep:
        print(f"{keep()} new messages in {KEPT}")
        return 0
    chats, own = sessions(), os.environ.get("CLAUDE_CODE_SESSION_ID")      # the chat that calls this: more than one can be open
    files = [a.file] if a.file else chats if a.all_chats else [file for file in chats if file.stem == own] if own else chats[-1:]
    if not files and not (a.all_chats and any(KEPT.glob("*.jsonl"))):
        print(f"No session file of this chat in {SESSIONS}; --all-chats looks through all of them.", file=sys.stderr)
        return 1
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=a.days * 24 if a.days else a.hours)
    closed, wanted, shown = closed_words(), [word.lower() for word in a.find or []], 0
    rows = [row for file in files if file.stat().st_mtime >= since.timestamp() for row in talk(recent(file, since), since)]
    if a.all_chats and not a.file:
        there = {row[:2] for row in rows}
        rows += [row for row in kept(since) if row[:2] not in there]       # the chats whose session files are gone
    for when, who, text in sorted(rows, key=lambda row: row[0]):
        if a.only and who != a.only or not all(word in text.lower() for word in wanted):
            continue
        text = open_lines(text, closed)
        if a.promises and who == "agent":
            parts = [part.strip() for part in re.split(r"(?<=[.!?:])\s+|\n+", text)]
            text = "\n".join(f"  {part}" for part in parts if len(part) > 12 and PROMISE.search(part))
        if text:
            shown += 1
            print(f"\n== {when:%a %b %d %H:%M} {who}\n{text}")
    return 0 if shown else 3


if __name__ == "__main__":
    sys.exit(main())
