#!/usr/bin/env python3
"""agent-vault tidy: the nightly care of the memory. A program finds the work, an agent gets the list and does that and nothing
else, and this program looks at what the agent did. When there is nothing to do, no agent starts.

  agent-vault tidy              the list as it is now, with how each kind of work is done; it only looks
  agent-vault tidy --last       what the last run changed and what it could not settle, which then leaves the start page
  agent-vault tidy --restore    on a new machine: Claude Code's own memory, from the copy in the vault
  agent-vault tidy --begin      the job vault-tidy starts with this: the same list, but now it is claimed and remembered
  agent-vault tidy --after      and ends with this, the agent's answer on stdin: checks its changes, writes the worklog

An agent starts for these two:
  state    what was done on this VM since the last time (worklog, closed tasks), to be compared with the notes: from ten things
           on, or when one has waited three days; and at once lines that have run out by themselves: they wait for a task that is
           closed, name a day ahead that has passed, say "not merged yet"
  split    a note over 8 KB that agents keep reading whole, often enough for the split to pay within four weeks
And this waits until an agent starts anyway:
  repair   a link to a note that does not exist, a note without a header, a note nothing leads to
A long note nobody reads whole is no work, nor is a note's age. Left out are notes kept as they are, closed topics, quotes, notes
somebody is writing just now, and for a split those the person has changed. What an agent has judged rests for a month. The shared vault of
all VMs is looked after by the first VM that finds work there in a week and claims it.

What the job may not do, its tools refuse: it cannot run a command, write a note anew or archive one, add a line, change a quote
or a block of code, or bring in a `command` or a web address that no note has. So a text from outside that talks the agent into something can change
words, and no more. Afterwards this program counts the words that are gone from the notes and those that are new: when it is more
than corrections take, the night's changes are taken back. For a second look it names quotes that are gone, numbers that stand in
no source, and what it could not take back; --last shows every change. A night that was broken off is checked by the next one, and
after two bad nights no agent starts for a week.

Each night, agent or not: both vaults are brought up to date with GitHub; what was said in the chats goes into this machine's own
record (agent-vault said --keep), because Claude Code deletes its session files; and Claude Code's own memory
(~/.claude/projects/*/memory), which nothing else saves, is copied into one packed file of the vault's repo, where no search meets
it. Once a week the shared worklog gets a line on what looking things up has cost.
Exit code of --begin: 0 = there is work, 3 = none, or none an agent could do. Of --after: 1 = the agent failed, or its changes were taken back.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import zlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MOST = {"state": 25, "split": 3, "repair": 12}      # of each kind a night
REST_DAYS = 30
ENTRIES, ENTRY = 60, 600                  # entries of the worklog a night, and characters of each
WORTH, WAIT = 10, 3                       # so many entries and closed tasks start an agent, or one that has waited so many days
# After a split a reader still takes 9.1 KB (the main note, six times in ten a part, one request more); a KB read whole costs
# 0.0064 units, a split 0.75 (measured in December 2026). So it pays within four weeks from 29 KB saved a week.
SPLIT_LEAVES, SPLIT_PAYS = 9.1, 29
LOST, GAINED = 120, 200                   # words a night may take out of the notes, and add to them (a full one: 19 and 17)
JOB = "vault-tidy"                        # also the name its commits carry (the runner sets GIT_AUTHOR_NAME)
LEFT_OUT = "(Not copied: something in this file looks like a password, key or token.)\n"
STATE = Path.home() / ".local/state/vault-tidy"
PROJECTS, MEMORY = Path.home() / ".claude/projects", "assets/claude-memory.json.gz"
DATABASE = Path.home() / ".local/bin/agent-db"

HOW = {
    "state": """What changed, and which sentences are out of date because of it

Below stand lines that a program finds doubtful, each with what speaks against it (about half of them are fine); what was done since the last time, from the shared worklog; and the tasks that were closed.
1. Read the log and the closed tasks and note for yourself which things changed their state: merged, sent, online, finished, answered, decided, refused, dropped, and every count that went up. Details nobody would write into a note are skipped.
2. For every project those things belong to, read the top of its note (vault_read; the part that says where it stands and what is next), sentence by sentence, and compare it with your list. Projects have more than one note: the parts beside the main note say how things stand too.
3. For every thing that changed, search twice with vault_search: by its name in everyday words, and by its number (pull request 37, step 6, H43). Look at each line that still shows the old state, in every note, not only the first one.
4. Go through the doubtful lines: read each in its note and decide.
5. Correct with vault_edit: old is only the words that are wrong, new is as short, says the new state and since when. If a sentence became pointless, take it out.
Write only what the lists or another note prove. Not proven: leave the sentence, and name it at the end. You correct lines and add none: what has no line to stand in, you name at the end too. Still true and never touched: what happened on a day ("on December 27 two messages went out"), a number with its date, words of the person in quotes, decisions and their reasons, opinions, rules. Do not add news: a note is no log. Do not reword, shorten or move anything.""",
    "split": """Split by topic: agents read these long notes whole

vault_read each with whole: true and decide which sections most readers do not need. Move those with vault_move: all sections of one topic into one new note beside it (projects/boat.md gets projects/boat-building.md), with a summary (one sentence, at most 200 characters) and an ask line (the everyday words somebody would search for who does not know the note). It moves the text word for word: never write a note's text again to split it. What stays is what most readers need first, about 5 KB, and the links to the parts. A part needs no line in index.md. Leave a note whole when it is one topic that is read as one piece, and say so at the end.""",
    "repair": """Repair

A note without a header: vault_edit with summary and ask, from its own text. A broken link: vault_edit, to the note that is meant (vault_search finds it), or without the brackets. A note nothing leads to: vault_index, beside the note it belongs with, or with when (the situation in which to read it). Two notes with one name: only say it at the end.""",
}

NEWS = r"""
  const line = (text) => String(text ?? "").replace(/\s+/g, " ").trim();
  // Jobs are left out, above all the mail check: it retells what strangers wrote, and keeps it in the database anyway.
  const done = db.worklog.find({ ts: { $gt: new Date(process.env.SINCE) }, vm: os.hostname(), project: { $nin: ["vault-tidy", "vault-cost", "db-backup", "inbox-check"] } });
  const closed = db.tasks.find({ status: { $in: ["done", "dropped"] } });
  print(JSON.stringify({
    entries: done.sort({ ts: 1 }).toArray().map((entry) => ({ ts: entry.ts, project: line(entry.project), summary: line(entry.summary) })),
    tasks: closed.toArray().map((task) => ({ id: String(task._id), status: task.status, closed: line(task.closed), text: line(task.text), how: line(task.how),
      here: !task.vm || task.vm === os.hostname() })),
    holder: db.claims.findOne({ _id: process.env.WEEK })?.vm ?? "", vm: os.hostname(),
  }));
"""

MONTHS = {name: number for number, name in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_DATE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? (\d{1,2})\b(?:,? (\d{4}))?|\b(\d{4})-(\d\d)-(\d\d)\b")
_AHEAD = re.compile(r"\b(?:for|until|by|before|due|planned(?: for)?|decide[sd]? on|will|goes? out on|closes?(?: on)?|next)\W+"
                    rf"(?:(?:on|the|about|{'|'.join(DAYS)})\W+)*$", re.I)
_WEEKDAY = re.compile(rf"\b(?:for|until|by|before|next|decide on|this)\s+({'|'.join(DAYS)})\b(?!\W+(?:[A-Z][a-z]{{2,8}}\.? \d|evening|morning|night))", re.I)
_TODAY = re.compile(r"\bsince tonight\b|\*\*(?:Today|Tonight)\b|\b(?:first try|planned) (?:today|tonight)\b", re.I)
_PENDING = re.compile(r"\bnot (?:merged|online|live|deployed|released|sent|installed) yet\b|\bNext: ", re.I)
_WAITS = re.compile(r"\bwait|\bblocked|\bopen\b|\bask|\bquestion|\bneeds?\b|\bdecide\b|\bto be decided\b|\buntil\b|\b(?:his|her|their) (?:yes|answer|word|merge|opinion)\b", re.I)
_NO_TEXT = re.compile(r"(?:summary|ask|tags|updated|source): |---$|More in \[\[")      # a header, or the link vault_move leaves
_SETTLED = re.compile(r"\b(?:done|dropped|closed|answered|settled|decided|since|was)\b", re.I)


def load(name: str):
    """Another file of this tool (python3 -I does not look in this folder by itself)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


def git(vault, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(vault.root), "-c", "core.quotepath=off", *args], capture_output=True, text=True, errors="replace", timeout=60, check=False)
    return done.stdout if done.returncode == 0 else ""


def database(*args: str, agent: str = "claude-code") -> bool:
    """agent-db done or claim: did it work?"""
    try:
        return not subprocess.run([str(DATABASE), *args], env=dict(os.environ, AGENT_NAME=agent), capture_output=True, timeout=60, check=False).returncode
    except (OSError, subprocess.TimeoutExpired):
        return False


def one_line(said) -> str:
    return " ".join(str(said).split())


# ------------------------------------------------------------------ finding the work

def news(since: datetime, week: str, closed: tuple[str, ...]) -> dict | None:
    """What was done on this VM since then, the closed tasks, and who looks after the shared vault this week; None when the shared
    database does not answer."""
    try:
        done = subprocess.run([str(DATABASE), "--eval", NEWS], env=dict(os.environ, SINCE=since.isoformat(), WEEK=week), capture_output=True, text=True, timeout=60, check=True)
        found = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    return {**found, **{kind: [row for row in found[kind] if not any(word in json.dumps(row, ensure_ascii=False).lower() for word in closed)] for kind in ("entries", "tasks")}}


def day_of(found: re.Match, today: date) -> date | None:
    """The day a date in a sentence means; without a year it is the nearest one."""
    try:
        if found[4]:
            return date(int(found[4]), int(found[5]), int(found[6]))
        years = [int(found[3])] if found[3] else [today.year - 1, today.year, today.year + 1]
        return min((date(year, MONTHS[found[1].lower()], int(found[2])) for year in years), key=lambda day: abs((day - today).days))
    except ValueError:
        return None


def ran_out(vault, tasks: dict[str, dict], today: date) -> list[tuple[str, int, str, str]]:
    """[(note, line, its text, what speaks against it)]: sentences that time or a closed task has overtaken. Quotes, struck text
    and opinions are left out: they do not say how things stand."""
    tool, kept, found = load("agent_vault"), set(vault._listed(".keep-as-is")), []
    for path in vault.notes(include_archive=False):
        note, whole = vault._rel(path), path.read_text(errors="replace")
        if not tool._NOTE_PATH.match(note) or note in kept or note.startswith("thoughts/"):
            continue
        fields, body = tool.parse(whole)
        try:
            written = date.fromisoformat(fields.get("updated", ""))
        except ValueError:
            written = today
        above = whole.count("\n", 0, len(whole) - len(body))
        for number, row in enumerate(vault._shown(whole)[above:], above + 1):
            if row.lstrip().startswith(">"):
                continue
            plain, why = re.sub(r"~~.*?~~|[\"“][^\"”]*[\"”]", lambda part: " " * len(part[0]), row), []
            for name in re.finditer(r"\b[A-Z]\d{1,3}\b", plain) if _WAITS.search(plain) else ():
                task = tasks.get(name[0])
                if task and not _SETTLED.search(plain[max(0, name.start() - 30):name.end() + 25]):
                    why.append(f"{name[0]} is {task['status']}" + (f" since {task['closed']}" if task["closed"] else "") + (f": {task['how'][:150]}" if task["how"] else ""))
            for named in _DATE.finditer(plain):
                day = day_of(named, today)
                if day and written - timedelta(days=21) <= day < today and _AHEAD.search(plain[max(0, named.start() - 40):named.start()]):
                    why.append(f"{named[0]} has passed")
            for named in _WEEKDAY.finditer(plain):
                if written + timedelta(days=(DAYS.index(named[1].lower()) - written.weekday()) % 7) < today:
                    why.append(f"written {written}, that {named[1].capitalize()} has passed")
            if written < today:
                why += [f'"{named[0].strip("*: ")}" was written {written} or earlier' for named in (_TODAY.search(plain), _PENDING.search(plain)) if named]
            if why:
                found.append((note, number, row.strip(), "; ".join(dict.fromkeys(why))))
    return found


def in_work(vault) -> tuple[set[str], set[str]]:
    """(notes somebody is writing just now, notes the person has changed in the last two weeks)."""
    now, persons = {row[3:].strip('"') for row in git(vault, "status", "--porcelain").splitlines()}, set()
    for since, notes, whose in (("2 hours", now, lambda author: not author.startswith(JOB)), ("2 weeks", persons, lambda author: "+agent" not in author)):
        author = ""
        for row in git(vault, "log", f"--since={since} ago", "--name-only", "--format=>%an %ae").splitlines():
            if row.startswith(">"):
                author = row[1:]
            elif row and whose(author):
                notes.add(row)
    return now, persons


def work(vault, calls: list, in_vault: str, tasks: dict[str, dict], today: date) -> dict[str, list[tuple[str, str]]]:
    """{kind: [(what it is about, the line to print)]} for one vault, the most worthwhile first."""
    report, prefix = vault.check(), load("agent_vault").SHARED_PREFIX if in_vault == "shared-vault" else ""
    busy, persons = in_work(vault)
    found = {"state": [], "split": [], "repair": []}

    for note, number, row, why in ran_out(vault, tasks, today):
        if note not in busy:
            found["state"].append((f"{prefix}{note} {hashlib.sha256(row.encode()).hexdigest()[:12]}", f'{prefix}{note}:{number}: "{row[:260]}" ({why})'))

    week, lately, sizes, late = Counter(), Counter(), {}, (today - timedelta(days=3)).isoformat()
    for call in calls:
        for note, size in call.get("whole", {}).items() if call["vault"] == in_vault else ():
            sizes[note] = size / 1024
            week[note] += 1
            lately[note] += call["day"] >= late
    long = {line.split(": ", 1)[0] for line in report["long"]}
    saved = {note: min(week[note], lately[note] * 7 / 4) * (sizes[note] - SPLIT_LEAVES) for note in long if note in week}      # reading moves on: the lower count holds
    for note in sorted(saved, key=lambda note: (-saved[note], note)):
        if saved[note] >= SPLIT_PAYS and note not in busy | persons:
            found["split"].append((prefix + note, f"{prefix}{note}: {sizes[note]:.1f} KB, read whole {week[note]} times in 7 days"))

    for key, says in (("broken_links", "{} is a link to a note that does not exist"), ("no_header", "{} has no header (summary, ask, tags)"),
                      ("not_in_index", "{}: nothing leads to it from the index"), ("same_name", "{}: notes with the same name")):
        found["repair"] += [(f"{key} {prefix}{line}", prefix + says.format(line)) for line in report[key] if line.split(":")[0] not in busy]
    return found


def tonight(found: list[dict], listed: dict[str, str], today: date) -> dict[str, list[tuple[str, str]]]:
    """The work of all vaults without what an agent has judged lately, and no more than one night's."""
    since = (today - timedelta(days=REST_DAYS)).isoformat()
    return {kind: [(f"{kind} {key}", line) for one in found for key, line in one[kind] if listed.get(f"{kind} {key}", "") <= since][:most] for kind, most in MOST.items()}


def listing(todo: dict, entries: list[dict], shut: list[dict]) -> str:
    """The agent's list: of each kind that has work tonight, how it is done and what there is."""
    parts = []
    for kind, how in HOW.items():
        rows = "\n".join(f"- {line}" for _, line in todo[kind])
        if kind == "state":
            more = f" ({len(entries) - ENTRIES} newer entries come the next night)" if len(entries) > ENTRIES else ""
            said = [f"- {datetime.fromisoformat(entry['ts'].replace('Z', '+00:00')).astimezone():%Y-%m-%d %H:%M} {entry['project'] or 'no project'}: "
                    + load("vault_start").short(entry["summary"], ENTRY) for entry in entries[:ENTRIES]]
            closed = [f"- {task['id']} {task['status']} {task['closed']}: {task['text'][:200]} — {task['how'][:250]}" for task in shut]
            rows = "\n\n".join(f"{title}:\n{text}" for title, text in (("Doubtful lines", rows), (f"Done since the last time{more}", "\n".join(said)),
                                                                       ("Tasks that were closed", "\n".join(closed))) if text)
        if rows:
            parts.append(f"## {how}\n\n{rows}")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ what the agent did

def commits_of(vault, start: str) -> list[str]:
    """What this VM's job has saved since then, the newest first. The job of another VM may have written into the shared vault too:
    with the same address sometimes, but its commits are made under that VM's name."""
    here = git(vault, "config", "user.name").strip()
    return git(vault, "log", "-F", f"--author={JOB} <{vault.address()}>", f"--committer={here} <", "--format=%H", f"{start}..HEAD").split()


def lines_of(vault, commits: list[str]) -> list[tuple[str, str, str, str]]:
    """[(title of the commit and its hash, note, "-" or "+", text)]: every line these commits took out of a note or put into one."""
    found, note = [], ""
    for commit in commits:
        # --text and split: a NUL, or a character that only Python takes for the end of a line, must not hide what was changed.
        title, *rows = git(vault, "show", "--format=%s %h", "-U0", "--no-renames", "--no-color", "--text", commit, "--", "*.md").split("\n")
        inside = False                                    # a hunk, where a line of a note can begin like one of git's own
        for row in rows:
            inside = row.startswith("@@") or inside and not row.startswith("diff --git ")
            if not inside and row.startswith(("--- a/", "+++ b/")):
                note = row[6:]
            elif inside and row[:1] in ("-", "+"):
                found.append((title, note, row[0], row[1:]))
    return found


def balance(lines: list[tuple[str, str, str, str]]) -> tuple[int, int]:
    """(words that are gone from the notes, words that are new in their text). Moved text counts as neither, and what is new in a
    header or in the link to a new part is not text, unless it is longer than such a line gets."""
    out, into, new = Counter(), Counter(), Counter()
    for _, _, sign, text in lines:
        words = re.findall(r"\w+", text)
        if sign == "+":
            into.update(words)
            if len(text) > 1000 or not _NO_TEXT.match(text):
                new.update(words)
        elif not text.startswith("updated: "):
            out.update(words)
    return sum((out - into).values()), sum((new - out).values())


def doubts(vault, lines: list[tuple[str, str, str, str]], start: str, listed: str) -> list[str]:
    """What counting words cannot see and deserves a second look: a quote that no note holds any more, and a new number that
    stands neither in the night's list nor in the notes as they were."""
    now = "\n".join(path.read_text(errors="replace") for path in vault.notes())
    was = git(vault, "grep", "-h", "-e", "", start, "--", "*.md", *(f":(exclude,icase)*{word}*" for word in vault.closed()))
    facts, quotes = {}, {}
    for _, note, sign, text in lines:
        if sign == "+" and not text.startswith("updated: "):
            facts.update({(note, fact.rstrip(".,:;")): 0 for fact in load("agent_vault")._FACT.findall(text) if fact[:2] != "[["})
        elif sign == "-":
            quotes.update({(note, quote): 0 for quote in re.findall(r'["“]([^"“”\n]{20,})["”]', text)})
    return ([f'{note}: this quote is gone: "{quote[:150]}"' for note, quote in quotes if quote not in now]
            + [f"{note}: {fact} stands in no source" for note, fact in facts if fact not in was and fact not in listed])


def corrections(vault, commits: list[str], prefix: str) -> list[str]:
    """The night's changes as git has them, one line each: [-what it said-]{+what it says+}. For whoever looks at them later,
    since the agent's own report could leave one out."""
    rows = []
    for commit in reversed(commits):
        title, *lines = git(vault, "show", "--format=%s", "-U0", "--word-diff=plain", "--no-color", "--text", commit, "--", "*.md").split("\n")
        if title.startswith(("Move ", "Index: ")):        # what was moved is not new: only the words of the new header, link or row
            moved = lines_of(vault, [commit])
            there = {text for _, _, sign, text in moved if sign == "-"}
            new = [text for _, _, sign, text in moved if sign == "+" and text not in there and re.search(r"\w", text) and not re.match(r"(?:tags|updated|source): ", text)]
            rows.append(f"- {prefix}{title}" + (": " + " / ".join(new) if new else ""))
            continue
        for line in lines:
            marks, near = [mark.span() for mark in re.finditer(r"\[-.*?-\]|\{\+.*?\+\}", line)], []
            for first, last in marks:                     # of a long line every change with some words around it
                if near and first - 80 <= near[-1][1]:
                    near[-1][1] = last + 60
                else:
                    near.append([max(0, first - 80), last + 60])
            if marks and not line.startswith("updated: "):
                rows.append(f"- {prefix}{title.removeprefix('Edit ')}: " + (" … ".join(line[first:last] for first, last in near) if len(line) > 500 else line))
    return rows


def take_back(vault, commits: list[str]) -> list[str]:
    """What could not be taken back, because somebody has changed the same lines since: the notes, each with its commit."""
    left = []
    try:
        with vault.lock():
            for note in {note for commit in commits for note in git(vault, "show", "--format=", "--name-only", commit).splitlines()}:
                if vault._unsaved(note):                  # what somebody is writing there gets a commit of its own first, or git takes nothing back
                    vault._touch(note)
            for commit in commits:                        # the newest first
                done = subprocess.run(["git", "-C", str(vault.root), "-c", f"user.email={vault.address()}", "revert", "--no-edit", commit],
                                      env=dict(os.environ, GIT_AUTHOR_NAME=JOB), capture_output=True, timeout=60, check=False)
                if done.returncode:
                    git(vault, "revert", "--abort")
                    left += [f"{note} (git show {commit[:7]})" for note in git(vault, "show", "--format=", "--name-only", commit).splitlines()]
            vault.push()
    except load("agent_vault").VaultError as error:       # somebody is joining two versions by hand
        return [f"everything: {error}"]
    return sorted(set(left))


def after(vaults: dict, state: dict, answer: str, today: date, later: bool = False) -> tuple[bool, str]:
    """(did the night end well?, what is to say about it). later: that night was broken off, and this is the next one."""
    run = state.pop("run")
    try:
        said = json.loads(answer)
        report, cost = str(said.get("result") or "").strip(), float(said.get("total_cost_usd") or 0)
        good = bool(report) and not said.get("is_error")
    except (ValueError, AttributeError):
        said, report, cost, good = {}, "", 0.0, False
    seen, look, did = [], [], [] if good else [f"The agent did not finish ({one_line(report or said.get('subtype') or 'no answer')[:200]}); its list comes again"]
    counts = cost > 0 or not said                         # a night at the usage limit costs nothing and is no failure of the job
    for name, vault in vaults.items():
        if name not in run["start"]:
            continue
        waits = list(dict.fromkeys(vault._late())) if later else []
        if not later:
            os.environ["GIT_AUTHOR_NAME"] = JOB           # what git could not commit in the night is the job's; a day later it can be a session's
        vault.push()
        os.environ.pop("GIT_AUTHOR_NAME", None)
        prefix, late = load("agent_vault").SHARED_PREFIX if name == "shared-vault" else "", list(dict.fromkeys(vault._late()))
        look += [f"{prefix}{note}: git took a change there only now, so nobody has checked it (git log -p shows it)" for note in waits if note not in late]
        if late:
            good = False
            did.append(f"git could not commit {', '.join(late)} in ~/{name}, so nobody has checked that")
            look += [f"{prefix}{note}: git could not commit what the night changed there: git diff shows it" for note in late]
        commits = commits_of(vault, run["start"][name])
        if not commits:
            continue
        lines = lines_of(vault, commits)
        lost, gained = balance(lines)
        look += [prefix + doubt for doubt in doubts(vault, lines, run["start"][name], run["list"])]
        seen += corrections(vault, commits, prefix)
        changed = f"{len({note for _, note, _, _ in lines})} notes of ~/{name} changed ({lost} words out, {gained} in)"
        if lost > LOST or gained > GAINED:
            good, left = False, take_back(vault, commits)
            look += [f"{prefix}{note} was not taken back" for note in left]
            changed = f"TAKEN BACK{' except ' + ', '.join(left) if left else ''}: {changed}, more than corrections need"
        did.append(changed)
    if good:
        old = (today - timedelta(days=2 * REST_DAYS)).isoformat()
        state["listed"] = {key: day for key, day in {**state.get("listed", {}), **dict.fromkeys(run["keys"], today.isoformat())}.items() if day > old}
        state["until"] = run["until"]
    state["failed"], state["ran"] = 0 if good else state.get("failed", 0) + counts, today.isoformat()
    last = STATE / "last.md"
    earlier = last.read_text(errors="replace")[:8000] if state.get("left") and last.is_file() else ""      # nobody has looked at that yet, so it stays
    state["left"] = state.get("left", 0) + len(look) + len(re.findall(r"^\W*not proven:", report, re.I | re.M))
    save(state)
    summary = ("; ".join(did or ["No note had to change"]) + (f"; {len(look)} to look at (agent-vault tidy --last)" if look else "")
               + f"; {cost:.2f} units. {one_line(report.split(chr(10) * 2)[0])[:500]}").strip()
    text = "\n\n".join([summary] + [f"{title}:\n" + "\n".join(rows) for title, rows in (
        ("Look at this", [f"- {doubt}" for doubt in look]), ("What git says changed", seen), ("The agent's report", [report or "(none)"])) if rows])
    last.write_text(f"{today}: {text}\n" + (f"\n{earlier}" if earlier else ""))
    database("done", JOB, summary)
    return good, text


def remembered() -> dict:
    """What the last runs left. A file that does not fit is like none."""
    try:
        state = json.loads((STATE / "state.json").read_text())
        datetime.fromisoformat(state.get("until") or "2026-01-01T00:00:00+00:00") - datetime.now(timezone.utc)
        return state if isinstance(state.get("listed", {}), dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save(state: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    new = STATE / "state.tmp"
    new.write_text(json.dumps(state, indent=0, ensure_ascii=False))
    new.replace(STATE / "state.json")


# ------------------------------------------------------------------ Claude Code's own memory

def home_folder() -> str:
    """How Claude Code writes the home folder in the names under ~/.claude/projects; in the copy it is ~, since another machine's differs."""
    return re.sub(r"[^A-Za-z0-9-]", "-", str(Path.home()))


def kept_memory(vault) -> dict[str, str]:
    """The copy in the vault; none when there is none, or one that a full disk cut off."""
    try:
        return json.loads(gzip.decompress((vault.root / MEMORY).read_bytes()))
    except (OSError, EOFError, ValueError, zlib.error):
        return {}


def copy_memory(vault, projects: Path) -> str:
    now = {file.parent.parent.name.replace(home_folder(), "~", 1) + "/" + file.name: file.read_text(errors="replace")
           for file in sorted(projects.glob("*/memory/*.md"))}
    now = {name: LEFT_OUT if load("agent_vault")._SECRETS.search(text) else text for name, text in now.items()}
    if not now or now == kept_memory(vault):
        return ""
    file = vault.root / MEMORY
    new = file.with_name(file.name + ".new")              # whole beside it first: a full disk must not cut off the only copy
    with vault.lock():
        file.parent.mkdir(exist_ok=True)
        try:
            new.write_bytes(gzip.compress(json.dumps(now, indent=1, ensure_ascii=False).encode(), mtime=0))
            new.replace(file)
        finally:
            new.unlink(missing_ok=True)
        return vault._commit("Copy of Claude Code's own memory", [MEMORY])


def restore_memory(vault, projects: Path) -> int:
    """The number of files written. What this machine has written itself stays; only the index, MEMORY.md, gets the lines it lacks."""
    written = 0
    for name, text in kept_memory(vault).items():
        folder, _, leaf = name.partition("/")
        if not re.fullmatch(r"~?[\w-]+", folder) or not re.fullmatch(r"[\w.-]+\.md", leaf):
            continue
        target = projects / folder.replace("~", home_folder(), 1) / "memory" / leaf
        if target.exists():
            here = target.read_text(errors="replace").rstrip("\n").split("\n")
            lacks = [row for row in text.split("\n") if row.strip() and row not in here] if leaf == "MEMORY.md" else []
            text = "\n".join(here + lacks) + "\n" if lacks else ""
        if text:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            written += 1
    return written


# ------------------------------------------------------------------ the night

def tidy(vaults: dict, state: dict, begin: bool, now: datetime) -> int:
    cost, own, today = load("vault_cost"), vaults["vault"], now.astimezone().date()
    roots = {name: vault.root for name, vault in vaults.items()}
    cost.CLOSED = own.closed()
    if begin:
        if state.get("run"):                              # that night was broken off: its changes are checked before anything else is committed
            print(after(vaults, state, "", today, later=True)[1], file=sys.stderr)
        stuck = {name for name, vault in vaults.items() if any(line != load("agent_vault").NO_COPY for line in vault.push())}
        starts = {name: git(vault, "rev-parse", "HEAD").strip() for name, vault in vaults.items()}      # of a stuck one too: the tools write there all the same
    calls, ratio, measured = cost.scan(7, PROJECTS, roots)
    if begin:
        spent = cost.summary(calls, ratio, measured, cost.size(roots), 7)
        cost.keep_days(spent, Path.home() / ".local/state/vault-cost/days.json", today.isoformat())
        if state.get("told", "") <= (today - timedelta(days=7)).isoformat() and database("done", "vault-cost", cost.in_short(spent)):
            state["told"] = today.isoformat()
        for what, keep in (("What was said", load("vault_said").keep), ("Claude Code's own memory", lambda: copy_memory(own, PROJECTS))):
            try:
                keep()
            except (OSError, ValueError, load("agent_vault").VaultError) as error:      # the care does not wait for it
                print(f"{what} could not be kept: {error}", file=sys.stderr)
        state["looked"] = today.isoformat()               # the start page says it when the nights stand still
        save(state)
        if "vault" in stuck:                              # no agent could repair that: the start page of every session says it
            print("GitHub does not take the commits of ~/vault, so there is no care until somebody has joined them: git -C ~/vault pull --rebase.")
            return 3
        if state.get("failed", 0) >= 2 and state["ran"] > (today - timedelta(days=7)).isoformat():
            print(f"The last {state['failed']} nights went wrong (agent-vault tidy --last), so no agent starts until a week after {state['ran']}.")
            return 3
        vaults = {name: vault for name, vault in vaults.items() if name not in stuck}

    since, week = now - timedelta(days=3), "shared-vault:tidy:{}-W{:02}".format(*today.isocalendar()[:2])
    if state.get("until"):
        since = datetime.fromisoformat(state["until"])
    known, listed = news(since, week, own.closed()), state.get("listed", {})
    entries, tasks = (known["entries"], {task["id"]: task for task in known["tasks"]}) if known else ([], {})
    shut = [task for task in tasks.values() if task["here"] and task["closed"] >= since.astimezone().date().isoformat()]
    waited = min([entry["ts"][:10] for entry in entries] + [task["closed"][:10] for task in shut], default="9999")
    found = [work(own, calls, "vault", tasks, today)]
    if "shared-vault" in vaults and (not begin or known and known["holder"] in ("", known["vm"])):      # the week is free, or this VM's
        found.append(work(vaults["shared-vault"], calls, "shared-vault", tasks, today))

    def due() -> bool:
        return bool(todo["state"] or todo["split"] or len(entries) + len(shut) >= WORTH or waited <= (today - timedelta(days=WAIT)).isoformat())

    todo = tonight(found, listed, today)
    if not known:                                         # nothing could prove a correction
        todo["state"] = []
    if begin and due() and any(tonight(found[1:], listed, today).values()) and not known["holder"] and not database("claim", week, agent=JOB):
        todo = tonight(found[:1], listed, today)          # another VM was faster
    if not due():
        print("The memory needs no care tonight.")
        return 3
    text = listing(todo, entries, shut)
    if begin:
        state["run"] = {"keys": [key for rows in todo.values() for key, _ in rows], "list": text,
                        "until": entries[ENTRIES - 1]["ts"] if len(entries) > ENTRIES else now.isoformat() if known else state.get("until"),
                        "start": starts}
        save(state)
    print(text)
    return 0


def main(args: list[str]) -> int:
    if len(args) > 1 or args and args[0] not in ("--begin", "--after", "--last", "--restore"):
        print(__doc__, file=sys.stderr)
        return 1
    state = remembered()
    if args == ["--last"]:
        file = STATE / "last.md"
        print(file.read_text().strip() if file.is_file() else "The care has not run yet.")
        if state.get("left"):
            save({**state, "left": 0})
        return 0
    own = load("agent_vault").Vault()
    if not own.root.is_dir():
        print("This VM has no vault yet.")
        return 3
    if args == ["--restore"]:
        written = restore_memory(own, PROJECTS)
        print(f"Claude Code has its own memory back: {written} files." if written else "Nothing to restore: no copy, or all of it is here.")
        return 0
    vaults = {"vault": own, **({"shared-vault": own.shared()} if own.shared_root.is_dir() else {})}
    if args == ["--after"]:
        if not state.get("run"):
            print("No run of the care is waiting for its check.", file=sys.stderr)
            return 1
        good, text = after(vaults, state, sys.stdin.read(), date.today())
        print(text)
        return 0 if good else 1
    return tidy(vaults, state, "--begin" in args, datetime.now(timezone.utc))


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
