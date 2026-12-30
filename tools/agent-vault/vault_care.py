#!/usr/bin/env python3
"""agent-vault care: the nightly care of the memory. A program finds the work, an agent gets the list and does that and nothing
else, and this program looks at what the agent did. When there is nothing to do, no agent starts.

  agent-vault care              tonight's list, with how each kind of work is done (the job vault-care runs this first)
  agent-vault care --after      the end of the job, with the agent's answer on stdin: checks its changes, writes the worklog
  agent-vault care --last       what the last run changed, and which lines it could not prove
  agent-vault care --look       the list as it would be now; nothing is remembered, claimed or pushed
  agent-vault care --restore    on a new machine: Claude Code's own memory, from the copy in the vault

An agent starts for these two:
  state    what was done on this VM since the last time (worklog, closed tasks), to be compared with the notes; and lines that
           have run out by themselves: they wait for a task that is closed, name a day ahead that has passed, say "not merged yet"
  split    a note over 8 KB that agents keep reading whole, often enough for the split to pay within four weeks
And this waits until an agent starts anyway:
  repair   a link to a note that does not exist, a note without a header, a note nothing leads to, conflict marks
A long note nobody reads whole is no work, nor is a note's age. Left out are notes kept as they are, closed topics, notes somebody
is writing just now, and for a split those the person has changed. What an agent has judged rests for a month. The shared vault of
all VMs is looked after by the first VM that finds work there in a week and claims it.

What the job may not do, its tools refuse: it cannot write a note anew, archive one, or run a command. Afterwards this program
counts the words that are gone from the notes and those that are new. More than corrections take, and the night's changes are
taken back.

Each night, agent or not: both vaults are brought up to date with GitHub; what was said in the chats goes into this machine's own
record (agent-vault said --keep), because Claude Code deletes its session files; and Claude Code's own memory
(~/.claude/projects/*/memory), which nothing else saves, is copied into one packed file of the vault's repo, where no search meets it.
Exit code: 0 = there is work, 3 = none, or none an agent could do. With --after: 1 = the agent failed or its changes were taken back.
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
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MOST = {"state": 25, "split": 3, "repair": 12}      # of each kind a night
REST_DAYS = 30
ENTRIES, ENTRY, WORTH = 60, 600, 3        # entries of the worklog a night, characters of each; fewer than 3 wait for the next night
# After a split a reader still takes 9.1 KB (the main note, six times in ten a part, one request more); a KB read whole costs
# 0.0064 units, a split 0.75 (measured in December 2026). So it pays within four weeks from 29 KB saved a week.
SPLIT_LEAVES, SPLIT_PAYS = 9.1, 29
LOST, GAINED = 120, 200                   # words a night may take out of the notes, and add to them (a full one: 19 and 17)
JOB = "vault-care"                        # also the name its commits carry (the runner sets GIT_AUTHOR_NAME)
STATE = Path.home() / ".local/state/vault-care"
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
Write only what the lists or another note prove. Not proven: leave the sentence, and name it at the end. Still true and never touched: what happened on a day ("on December 27 two messages went out"), a number with its date, words of the person in quotes, decisions and their reasons, opinions, rules. Do not add news: a note is no log. Do not reword, shorten or move anything.""",
    "split": """Split by topic: agents read these long notes whole

vault_read each with whole: true and decide which sections most readers do not need. Move those with vault_move: all sections of one topic into one new note beside it (projects/boat.md gets projects/boat-building.md), with a summary (one sentence, at most 200 characters) and an ask line (the everyday words somebody would search for who does not know the note). It moves the text word for word: never write a note's text again to split it. What stays is what most readers need first, about 5 KB, and the links to the parts. A part needs no line in index.md. Leave a note whole when it is one topic that is read as one piece, and say so at the end.""",
    "repair": """Repair

A note without a header: vault_edit with summary and ask, from its own text. A broken link: vault_edit, to the note that is meant (vault_search finds it), or without the brackets. A note nothing leads to: vault_index, beside the note it belongs with, or with when (the situation in which to read it). Conflict marks: keep what is true of both texts, take the marks out. Two notes with one name: only say it at the end.""",
}

NEWS = r"""
  const line = (text) => String(text ?? "").replace(/\s+/g, " ").trim();
  // Jobs are left out, above all the mail check: it retells what strangers wrote, and keeps it in the database anyway.
  const done = db.worklog.find({ ts: { $gt: new Date(process.env.SINCE) }, vm: os.hostname(), project: { $nin: ["vault-care", "db-backup", "inbox-check"] } });
  const closed = db.tasks.find({ status: { $in: ["done", "dropped"] } });
  print(JSON.stringify({
    entries: done.sort({ ts: 1 }).toArray().map((entry) => ({ ts: entry.ts, project: line(entry.project), summary: line(entry.summary) })),
    tasks: closed.toArray().map((task) => ({ id: String(task._id), status: task.status, closed: line(task.closed), text: line(task.text), how: line(task.how) })),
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
_SETTLED = re.compile(r"\b(?:done|dropped|closed|answered|settled|decided|since|was)\b", re.I)


def load(name: str):
    """Another file of this tool (python3 -I does not look in this folder by itself)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


def git(vault, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(vault.root), "-c", "core.quotepath=off", *args], capture_output=True, text=True, timeout=60, check=False)
    return done.stdout if done.returncode == 0 else ""


def one_line(said) -> str:
    return " ".join(str(said).split())


# ------------------------------------------------------------------ finding the work

def news(since: datetime, closed: tuple[str, ...]) -> dict | None:
    """What was done on this VM since then, and the closed tasks; None when the shared database does not answer."""
    try:
        done = subprocess.run([str(DATABASE), "--eval", NEWS], env=dict(os.environ, SINCE=since.isoformat()), capture_output=True, text=True, timeout=60, check=True)
        found = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    return {kind: [row for row in found[kind] if not any(word in json.dumps(row, ensure_ascii=False).lower() for word in closed)] for kind in ("entries", "tasks")}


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
    tool, kept, closed, found = load("agent_vault"), set(vault._listed(".keep-as-is")), vault.closed(), []
    for path in vault.notes(include_archive=False):
        note, whole = vault._rel(path), path.read_text(errors="replace")
        if not tool._NOTE_PATH.match(note) or note in kept or note.startswith("thoughts/"):
            continue
        fields, body = tool.parse(whole)
        try:
            written = date.fromisoformat(fields.get("updated", ""))
        except ValueError:
            written = today
        for number, row in enumerate(body.split("\n"), whole.count("\n", 0, len(whole) - len(body)) + 1):
            if vault._names(row, closed):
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
    now = {row[3:].strip('"') for row in git(vault, "status", "--porcelain").splitlines()}
    now |= set(git(vault, "log", "--since=2 hours ago", "--name-only", "--format=").split())
    persons, agent = set(), True
    for row in git(vault, "log", "--since=2 weeks ago", "--name-only", "--format=>%ae").splitlines():
        if row.startswith(">"):
            agent = "+agent" in row
        elif row and not agent:
            persons.add(row)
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

    for key, says in (("torn", "{} has conflict marks"), ("broken_links", "{} is a link to a note that does not exist"), ("no_header", "{} has no header (summary, ask, tags)"),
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
            older = f" ({len(entries) - ENTRIES} older entries left out)" if len(entries) > ENTRIES else ""
            said = [f"- {datetime.fromisoformat(entry['ts'].replace('Z', '+00:00')).astimezone():%Y-%m-%d %H:%M} {entry['project'] or 'no project'}: "
                    + load("vault_start").short(entry["summary"], ENTRY) for entry in entries[-ENTRIES:]]
            closed = [f"- {task['id']} {task['status']} {task['closed']}: {task['text'][:200]} — {task['how'][:250]}" for task in shut]
            rows = "\n\n".join(f"{title}:\n{text}" for title, text in (("Doubtful lines", rows), (f"Done since the last time{older}", "\n".join(said)),
                                                                       ("Tasks that were closed", "\n".join(closed))) if text)
        if rows:
            parts.append(f"## {how}\n\n{rows}")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ what the agent did

def balance(vault, commits: list[str]) -> tuple[int, int, set[str]]:
    """(words these commits took out of the notes, words they added to their text, the notes they touched). Moved text counts as
    neither, and what is new in a header or in the link to a new part is not text."""
    out, into, new, notes = Counter(), Counter(), Counter(), set()
    for commit in commits:
        for row in git(vault, "show", "--format=", "-U0", "--no-renames", "--no-color", commit, "--", "*.md").splitlines():
            if row.startswith(("--- a/", "+++ b/")):
                notes.add(row[6:])
            elif row[:1] == "-" and row != "--- /dev/null" and not row.startswith("-updated: "):
                out.update(re.findall(r"\w+", row[1:]))
            elif row[:1] == "+":
                into.update(re.findall(r"\w+", row[1:]))
                if not re.match(r"\+(?:(?:summary|ask|tags|updated|source): |More in \[\[)", row):
                    new.update(re.findall(r"\w+", row[1:]))
    return sum((out - into).values()), sum((new - out).values()), notes


def corrections(vault, commits: list[str], prefix: str) -> list[str]:
    """The night's changes as git has them, one line each: [-what it said-]{+what it says+}. For whoever looks at them later,
    since the agent's own report could leave one out."""
    rows = []
    for commit in reversed(commits):
        title, *lines = git(vault, "show", "--format=%s", "-U0", "--word-diff=plain", "--no-color", commit, "--", "*.md").splitlines() or [""]
        if not title.startswith("Edit "):                 # moved or listed: no word of it is new
            rows.append(f"- {prefix}{title}")
            continue
        for line in lines:
            marks = [mark.span() for mark in re.finditer(r"\[-.*?-\]|\{\+.*?\+\}", line)]
            if marks and not line.startswith("updated: "):
                start = max(0, marks[0][0] - 80)
                rows.append(f"- {prefix}{title[5:]}: {'… ' * (start > 0)}{load('vault_start').short(line[start:marks[-1][1] + 60], 500)}")
    return rows


def take_back(vault, commits: list[str]) -> bool:
    mail = git(vault, "config", "user.email").strip()
    marked = mail if "+agent" in mail else mail.replace("@", "+agent@", 1)
    done = subprocess.run(["git", "-C", str(vault.root), "-c", f"user.email={marked}", "revert", "--no-edit", *commits], env=dict(os.environ, GIT_AUTHOR_NAME=JOB),
                          capture_output=True, timeout=60, check=False)
    if done.returncode:
        git(vault, "revert", "--abort")
    vault.push()
    return done.returncode == 0


def after(vaults: dict, state: dict, answer: str, today: date) -> int:
    run = state.pop("run", None)
    if not run:
        print("No run of the care is waiting for its check.", file=sys.stderr)
        return 1
    try:
        said = json.loads(answer)
        report, cost = str(said.get("result") or "").strip(), float(said.get("total_cost_usd") or 0)
        good = bool(report) and not said.get("is_error")
    except (ValueError, AttributeError):
        said, report, cost, good = {}, "", 0.0, False
    seen, did = [], [] if good else [f"The agent did not finish ({one_line(report or said.get('subtype') or 'no answer')[:200]}); its list comes again"]
    for name, start in run["start"].items():
        vault = vaults[name]
        vault.push()
        commits = git(vault, "log", "--format=%H", f"--author=^{JOB} <", f"{start}..HEAD").split()
        if not commits:
            continue
        lost, gained, notes = balance(vault, commits)
        seen += corrections(vault, commits, load("agent_vault").SHARED_PREFIX if name == "shared-vault" else "")
        changed = f"{len(notes)} notes of ~/{name} changed ({lost} words out, {gained} in)"
        if lost > LOST or gained > GAINED:
            good = False
            changed = f"{'TAKEN BACK' if take_back(vault, commits) else 'NOT TAKEN BACK, git revert stopped'}: {changed}, more than corrections need"
        did.append(changed)
    if good:
        old = (today - timedelta(days=2 * REST_DAYS)).isoformat()
        state["listed"] = {key: day for key, day in {**state.get("listed", {}), **dict.fromkeys(run["keys"], today.isoformat())}.items() if day > old}
        state["until"] = run["until"]
    save(state)
    summary = "; ".join(did or ["No note had to change"]) + f"; {cost:.2f} units. {one_line(report.split(chr(10) * 2)[0])[:500]}"
    report = "\n".join(["What git says changed:", *seen, ""] if seen else []) + f"\nThe agent's report:\n{report or '(none)'}"
    (STATE / "last.md").write_text(f"{today}: {summary}\n\n{report}\n")
    subprocess.run([str(DATABASE), "done", JOB, summary], env=dict(os.environ, AGENT_NAME="claude-code"), capture_output=True, timeout=60, check=False)
    print(f"{summary}\n\n{report}")
    return 0 if good else 1


def save(state: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    new = STATE / "state.tmp"
    new.write_text(json.dumps(state, indent=0, ensure_ascii=False))
    new.replace(STATE / "state.json")


# ------------------------------------------------------------------ Claude Code's own memory

def home_folder() -> str:
    """How Claude Code writes the home folder in the names under ~/.claude/projects; in the copy it is ~, since another machine's differs."""
    return re.sub(r"[^A-Za-z0-9-]", "-", str(Path.home()))


def copy_memory(vault, projects: Path) -> str:
    now = {file.parent.parent.name.replace(home_folder(), "~", 1) + "/" + file.name: file.read_text(errors="replace")
           for file in sorted(projects.glob("*/memory/*.md"))}
    now = {name: text for name, text in now.items() if not load("agent_vault")._SECRETS.search(text)}
    file = vault.root / MEMORY
    before = json.loads(gzip.decompress(file.read_bytes())) if file.is_file() else {}
    if not now or now == before:
        return ""
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(gzip.compress(json.dumps(now, indent=1, ensure_ascii=False).encode(), mtime=0))
    return vault._commit("Copy of Claude Code's own memory", [MEMORY])


def restore_memory(vault, projects: Path) -> int:
    """The number of files written. A workspace that has a memory already keeps it as it is."""
    file = vault.root / MEMORY
    kept = json.loads(gzip.decompress(file.read_bytes())) if file.is_file() else {}
    empty = {name.split("/")[0] for name in kept if not any((projects / name.split("/")[0].replace("~", home_folder(), 1) / "memory").glob("*.md"))}
    written = 0
    for name, text in kept.items():
        folder, _, leaf = name.partition("/")
        if folder in empty and re.fullmatch(r"~?[\w-]+", folder) and re.fullmatch(r"[\w.-]+\.md", leaf):
            target = projects / folder.replace("~", home_folder(), 1) / "memory" / leaf
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            written += 1
    return written


# ------------------------------------------------------------------ the night

def care(vaults: dict, state: dict, look: bool, now: datetime) -> int:
    cost, own, today = load("vault_cost"), vaults["vault"], now.astimezone().date()
    roots = {name: vault.root for name, vault in vaults.items()}
    cost.CLOSED = own.closed()
    if not look:
        stuck = {name for name, vault in vaults.items() if any(line != load("agent_vault").NO_COPY for line in vault.push())}
    calls, ratio, measured = cost.scan(7, PROJECTS, roots)
    if not look:
        cost.keep_days(cost.summary(calls, ratio, measured, cost.size(roots), 7), Path.home() / ".local/state/vault-cost/days.json", today.isoformat())
        for what, keep in (("What was said", load("vault_said").keep), ("Claude Code's own memory", lambda: copy_memory(own, PROJECTS))):
            try:
                keep()
            except (OSError, ValueError) as error:        # the care does not wait for it
                print(f"{what} could not be kept: {error}", file=sys.stderr)
        if "vault" in stuck:                              # no agent could repair that: the start page of every session says it
            print("GitHub does not take the commits of ~/vault, so there is no care until somebody has joined them: git -C ~/vault pull --rebase.")
            return 3
        vaults = {name: vault for name, vault in vaults.items() if name not in stuck}

    since = max(datetime.fromisoformat(state["until"]) if state.get("until") else now - timedelta(days=3), now - timedelta(days=7))
    known, listed = news(since, own.closed()), state.get("listed", {})
    entries, tasks = (known["entries"], {task["id"]: task for task in known["tasks"]}) if known else ([], {})
    shut = [task for task in tasks.values() if task["closed"] >= since.astimezone().date().isoformat()]
    found = [work(own, calls, "vault", tasks, today)]
    if "shared-vault" in vaults:
        shared = work(vaults["shared-vault"], calls, "shared-vault", tasks, today)
        week = "shared-vault:care:{}-W{:02}".format(*today.isocalendar()[:2])
        if any(tonight([shared], listed, today).values()) and (look or subprocess.run(
                [str(DATABASE), "claim", week], env=dict(os.environ, AGENT_NAME=JOB), capture_output=True, timeout=60, check=False).returncode == 0):
            found.append(shared)
    todo = tonight(found, listed, today)
    if not known:                                         # nothing could prove a correction
        todo["state"] = []
    if not (todo["state"] or todo["split"] or len(entries) + len(shut) >= WORTH):
        print("The memory needs no care tonight.")
        return 3
    if not look:
        state["run"] = {"keys": [key for rows in todo.values() for key, _ in rows], "until": now.isoformat() if known else state.get("until"),
                        "start": {name: git(vault, "rev-parse", "HEAD").strip() for name, vault in vaults.items()}}
        save(state)
    print(listing(todo, entries, shut))
    return 0


def main(args: list[str]) -> int:
    if len(args) > 1 or args and args[0] not in ("--look", "--after", "--last", "--restore"):
        print(__doc__, file=sys.stderr)
        return 1
    if args == ["--last"]:
        file = STATE / "last.md"
        print(file.read_text().strip() if file.is_file() else "The care has not run yet.")
        return 0
    own = load("agent_vault").Vault()
    if not own.root.is_dir():
        print("This VM has no vault yet.")
        return 3
    if args == ["--restore"]:
        written = restore_memory(own, PROJECTS)
        print(f"Claude Code has its own memory back: {written} files." if written else "Nothing to restore: no copy, or there is a memory already.")
        return 0
    vaults = {"vault": own, **({"shared-vault": own.shared()} if own.shared_root.is_dir() else {})}
    try:
        state = json.loads((STATE / "state.json").read_text())
    except (OSError, ValueError):
        state = {}
    if args == ["--after"]:
        return after(vaults, state, sys.stdin.read(), date.today())
    return care(vaults, state, "--look" in args, datetime.now(timezone.utc))


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
