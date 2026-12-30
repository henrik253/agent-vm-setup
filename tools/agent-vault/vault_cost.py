#!/usr/bin/env python3
"""agent-vault-cost: what looking things up in the vaults costs, and how much of it is wasted.

    agent-vault-cost             the last 7 days on this VM: cost per kind of look-up, the waste, the costliest notes
    agent-vault-cost --days 30   a longer window
    agent-vault-cost --misses    also the words of the searches that found nothing or missed: they show which note
                                 needs better "ask:" words
    agent-vault-cost --json      everything as JSON, for a program or a scheduled job

It reads the Claude Code transcripts of this VM (~/.claude/projects) and finds every tool call that looks something up
in the VM's vault (~/vault) or the shared vault (~/shared-vault): agent-vault's tools and its shell command, find.py, rg
or grep over a vault, cat/sed/head of a note, the Read tool. It prints numbers and note names, never what a note or
a person said. Codex sessions are not counted yet, nor the vault-care job's own runs: it reads whole notes to split
them, which is upkeep and not a look-up. The notes' sizes are read from AGENT_VAULT and AGENT_SHARED_VAULT when they
are set, the folders agent-vault works on.

The cost of one look-up is what its answer costs when it enters the context (written to the cache once), plus what it
costs to keep it there: every later request of the same context reads it from the cache again, until the context is
compacted or ends. In a long main chat the second part is the larger one. Units are a yardstick, not a bill: dollars per
million tokens, PRICE_WRITE for writing to the cache and PRICE_READ for reading from it.

Counted as waste:
  found nothing    a search that found nothing
  missed           a search that did not show the note the agent then opened, though the note holds most of the words, or
                   though a second search with like words found it (a note opened by habit is no miss)
  read again       a note read again while its first copy was still in the context, unchanged
  whole long note  of a whole note over 8 KB read at once, everything beyond the 2,000 tokens a passage would take

Limits it checks, so that the vault stays quick to search (lines starting with TOO): a note over 8 KB, an index.md
over 8 KB, waste over 15 % of the look-ups, fewer than 6 of 10 opened notes ranked first by the search before.

A topic the person has closed is counted and never named: one word per line in ~/vault/.closed-topics. A look-up
whose command names such a word, or a note whose path does, is never shown.

Every run also keeps the day totals in ~/.local/state/vault-cost/days.json, so that the trend outlives the transcripts
(Claude Code deletes old ones).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

CLOSED: tuple[str, ...] = ()                # filled by main() from the vault's .closed-topics
PRICE_WRITE, PRICE_READ = 8, 0.2           # dollars per million tokens: written to the cache (1 h), read from it
NOTE_MAX, INDEX_MAX, PASSAGE = 8 * 1024, 8 * 1024, 2000
CARE_RUNS = ("-agent-jobs-vault-care",)     # transcripts of the vault-care job (it runs in ~/agent-jobs/vault-care)
WASTE_MAX, FIRST_MIN = 0.15, 0.6
ANSWERS = 0.6                               # a note that holds this share of the searched words is one the search should have shown
LOOKUPS = ("start", "search", "read")      # what an agent pays to find something; "care" is upkeep, "write" is writing
FOLDERS = "projects|decisions|how-to|sites|notes|thoughts|agents|archive|log"
NOTE = re.compile(rf"(?<![\w-])((?:{FOLDERS})/[\w.-]+\.md)")
VAULT_PATH = re.compile(r"(?:~|\$HOME|/home/[^/\s]+)/(shared-vault|vault)(?=[/\s'\"]|$)")
VAULT_REF = re.compile(r"(?:~|\$HOME|/home/[^/\s]+)/(?:shared-vault|vault)(?:/[^\s'\"|;&)]*)?")
SHELL_TOOL = re.compile(r"(?:^|[\s;&|(/])agent-vault\s+(find|read|list|changes|check|care|log|call|said|cost|help)\b([^\n;&|]*)")
START_FILES = ("index.md", "README.md", "open.md")


def is_closed(text: str) -> bool:
    return any(word in text.lower() for word in CLOSED)


def without_filters(command: str) -> str:
    """The command without the parts that only leave a closed topic out (grep -v WORD, --glob '!*WORD*', ':!*WORD*'):
    such a look-up does not look into it."""
    for word in CLOSED:
        w = re.escape(word)
        command = re.sub(rf"(?i)\bgrep\s+-\w*v\w*\s+(?:-\w+\s+)*[\"']?{w}[\"']?(?=[\s|;&)\"']|$)"
                         rf"|(?:--glob[ =]|-g\s+)[\"']?![^\s\"']*{w}[^\s\"']*[\"']?|[\"']?:!?!?[^\s\"']*!?[^\s\"']*{w}[^\s\"']*[\"']?"
                         rf"|(?:!|-not)\s+-i?(?:name|path)\s+\S*{w}\S*", " ", command)
    return command


def classify(name: str, args: dict):
    """(kind, vault, notes, whole) for a tool call that looks into a vault, else None.
    kind: start (index, README, changes.py), search, read, care (find.py --check/--care, git log), write."""
    if name in ("Read", "Write", "Edit", "NotebookEdit"):
        m = VAULT_PATH.search(str(args.get("file_path", "")))
        if not m:
            return None
        rest = str(args["file_path"])[m.end():].lstrip("/")
        if name != "Read":
            return "write", m.group(1), [rest], False
        return ("start" if rest in START_FILES else "read"), m.group(1), [rest], not (args.get("offset") or args.get("limit"))
    if name.startswith("mcp__") and "vault" in name:
        return classify_tool(name.rsplit("__", 1)[-1], args)
    if name == "Bash":
        return classify_shell(str(args.get("command", "")))
    return None


def classify_tool(verb: str, args: dict):
    """One of agent-vault's tools, called over MCP or with 'agent-vault call'."""
    kind = {"vault_search": "search", "vault_read": "read", "vault_check": "care"}.get(verb, "write")
    note = str(args.get("path") or args.get("note") or "")
    vault = "shared-vault" if note.startswith("shared:") or args.get("vault") == "shared" else "vault"
    note = note.removeprefix("shared:")
    return kind, vault, [note] if note else [], kind == "read" and not (args.get("start") or args.get("lines"))


def classify_command(cmd: str):
    """agent-vault find, read, … in the shell."""
    verb, rest = SHELL_TOOL.search(cmd).groups()
    if verb == "call":
        tool, _, given = rest.strip().partition(" ")
        try:
            args = json.loads(given.strip().strip("'"))
        except ValueError:
            args = {}
        return classify_tool(tool, args if isinstance(args, dict) else {})
    kind = {"find": "search", "list": "search", "read": "read", "changes": "start", "check": "care", "care": "care", "log": "write"}.get(verb)
    if kind is None:
        return None                         # said, cost, help: they do not look into the notes
    notes = [n for n in NOTE.findall(rest) if not is_closed(n)] if kind == "read" else []
    whole = kind == "read" and not re.search(r"\.md[\"']?\s+\d", rest)
    return kind, "shared-vault" if kind == "read" and "shared:" in rest else "vault", notes, whole


def masked(cmd: str):
    """The command with the text of its quotes put aside (vault paths in them stay), so that a | inside a quote does
    not split it; and the body of a heredoc apart."""
    body = ""
    if "<<" in cmd:
        cmd, _, body = cmd.partition("<<")
    keep = lambda m: " ".join(x.group(0) for x in VAULT_REF.finditer(m.group(0))) or "Q"
    return re.sub(r"'[^']*'|\"[^\"]*\"", keep, cmd), body


def classify_shell(cmd: str):
    if SHELL_TOOL.search(cmd):
        return classify_command(cmd)
    refs = VAULT_REF.findall(cmd)
    in_vault = re.search(r"\bcd\s+(~|\$HOME|/home/[^/\s]+)/(shared-)?vault\b", cmd)
    if not refs and not in_vault:
        return None
    if refs and not in_vault and all(re.search(r"vault/tools/(?!find\.py|changes\.py)", r) for r in refs):
        return None                         # other programs that live in tools/ (usage.py, said.py, a project's tools)
    vault = "shared-vault" if refs and all("shared-vault" in r for r in refs) else "vault"
    bare, body = masked(cmd)
    parts = [p.strip() for p in re.split(r"\|\||&&|[;\n|]", bare) if p.strip()]
    first = lambda p: p.split()[0] if p.split() else ""
    def touches(p):
        return bool(VAULT_PATH.search(p) or "find.py" in p or "changes.py" in p
                    or (in_vault and first(p) in ("git", "cat", "sed", "head", "tail", "rg", "grep", "ls", "python3", "wc", "find")))
    notes = [n for n in NOTE.findall(cmd) if not is_closed(n)]
    for p in (p for p in parts if touches(p)):
        w = first(p)
        if re.search(r"find\.py\s+--(check|care)", p) or (w == "git" and re.search(r"\b(log|status|diff|show)\b", p)) or w in ("ls", "tree", "du"):
            kind = "care"
        elif (w == "git" and re.search(r"\b(add|commit|push|pull|mv|rm)\b", p)) or w in ("mv", "cp", "rm", "mkdir", "install", "ln"):
            kind = "write"
        elif "changes.py" in p:
            kind = "start"
        elif "find.py" in p or w in ("rg", "grep", "fd", "find"):
            kind = "search"
        elif w in ("cat", "sed", "head", "tail", "less", "awk", "wc", "nl"):
            kind = "start" if re.search(r"vault/(index|README|open)\.md", p) and not NOTE.search(p) else "read"
        elif w.startswith("python") and body:
            kind = "write" if re.search(r"write_text|open\([^)]*[\"']w|\.write\(", body) else "read"
        else:
            continue
        whole = kind == "read" and any(first(q) == "cat" for q in parts if touches(q))
        return kind, vault, notes, whole
    return None


def search_words(name: str, args: dict) -> str:
    if name.startswith("mcp__"):
        return str(args.get("query", ""))
    m = re.search(r"(?:python3?(?:\s+-\w+)*\s+\S*find\.py|(?:^|[\s;&|(/])agent-vault\s+find)\s+((?:(?!--|\d?>)[^|;&\n<>])+)", str(args.get("command", "")))
    return m.group(1).strip().strip("'\"")[:80] if m else ""


def judge(read: dict, turn: list, vault: Path | None) -> None:
    """Did the searches before this read show the note? Gives the read its rank in the last one, and marks the searches that
    missed it. Only searches since the last read count, and none that was sent together with this read."""
    note, searches = read["notes"][0], []
    for call in reversed([c for c in turn if c["answer"] != read["answer"]]):
        if call["kind"] == "read":
            break
        if call["kind"] == "search" and not call["closed"]:
            searches.insert(0, call)
    if not searches:
        return
    if note in searches[-1]["found"]:
        read["rank"] = searches[-1]["found"].index(note) + 1
    words = load("agent_vault").words_of
    try:
        holds = set(words(note.replace("/", " ").replace("-", " ") + " " + (vault / note).read_text(errors="replace")))
    except (OSError, TypeError):
        holds = set()
    last = set(words(searches[-1]["words"]))
    for search in searches:
        asked = set(words(search["words"]))
        # A note opened by habit, or known from elsewhere, holds few of the words: then the search did not miss it.
        if asked and not search["why"] and note not in search["found"] and (
                len(asked & holds) >= ANSWERS * len(asked) or ("rank" in read and len(asked & last) * 2 >= len(asked))):
            search.update(why="missed", wanted=note, wanted_in=read["vault"])


def load(name: str):
    """Another file of this tool (python3 -I does not look in this folder by itself)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def local_day(stamp) -> str:
    return f"{datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone():%Y-%m-%d}" if stamp else ""


def scan(days: int, root: Path, vaults: dict, now: datetime | None = None):
    """Every vault look-up of the last days: its size, how long it stayed in the context, its cost and its waste.
    Returns (calls, characters per token, number of measurements)."""
    now = now or datetime.now().astimezone()
    first_day = f"{now - timedelta(days=days - 1):%Y-%m-%d}"
    seen, calls, measured = set(), [], []
    for file in sorted(root.rglob("*.jsonl")):
        if "remote-control" in file.parts or file.stat().st_mtime < (now - timedelta(days=days)).timestamp():
            continue
        if file.relative_to(root).parts[0].endswith(CARE_RUNS):
            continue                                   # the care job reads whole notes to split them: upkeep, not look-ups
        uses, context, turn, in_context = {}, [], [], {}
        requests, last, between, clean = 0, None, [], True
        with file.open("rb") as lines:
            for line in lines:
                if not any(k in line for k in (b'"usage"', b"tool_result", b'"user"', b"compact_boundary")):
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                said = entry.get("message") or {}
                if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
                    for call, at in context:
                        call["kept_for"] = requests - at
                    context, in_context, requests = [], {}, 0
                    continue
                if entry.get("type") == "assistant" and said.get("usage"):
                    for block in said.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            uses[block.get("id")] = (block.get("name", ""), block.get("input") or {}, said.get("id"))
                    if last and last[0] == said.get("id"):
                        continue                       # one answer stands on several lines
                    u = said["usage"]
                    prompt = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                    if last and clean and len(between) == 1 and between[0][1] and between[0][0] >= 1500:
                        grew = prompt - last[1] - last[2]  # the prompt grew by the last answer and this one result
                        if grew > 100:
                            measured.append(between[0][0] / grew)
                    requests += 1
                    last, between, clean = (said.get("id"), prompt, u.get("output_tokens") or 0), [], True
                    continue
                if entry.get("type") != "user":
                    continue
                content = said.get("content")
                if not isinstance(content, list):
                    turn, clean = [], False
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        if isinstance(block, dict) and block.get("type") == "text" and not entry.get("isMeta"):
                            turn, clean = [], False
                        continue
                    use_id = block.get("tool_use_id")
                    name, args, answer = uses.get(use_id, ("", {}, None))
                    got = classify(name, args)
                    out = text_of(block.get("content"))
                    day = local_day(entry.get("timestamp"))
                    if got is None or use_id in seen or day < first_day:
                        between.append((len(out), False))
                        continue
                    seen.add(use_id)                   # a forked agent's transcript repeats its parent's results
                    kind, vault, notes, whole = got
                    closed = any(is_closed(without_filters(str(value))) for value in args.values())
                    call = {"day": day, "kind": kind, "vault": vault, "chars": len(out), "closed": closed,
                            "notes": [] if closed else [n for n in notes if not is_closed(n)],
                            "agent": file.name.startswith("agent-"), "kept_for": 0, "why": "", "answer": answer}
                    if kind == "search":
                        call["found"] = [] if closed else list(dict.fromkeys(n for n in NOTE.findall(out) if not is_closed(n)))
                        call["words"] = "" if closed else search_words(name, args)
                        if not out.strip() or "Nothing found" in out or out.strip() in ("[]", "---"):
                            call["why"] = "found nothing"
                    if kind in ("read", "start") and (name == "Read" or whole):
                        for n in call["notes"]:
                            if n in in_context:
                                call["why"] = "read again"
                            in_context[n] = requests
                    if kind == "write":
                        for n in call["notes"]:
                            in_context.pop(n, None)
                    if kind == "read" and not call["why"] and call["notes"]:
                        judge(call, turn, vaults.get(vault))
                    if whole and call["notes"]:
                        try:
                            sizes = {n: (vaults[vault] / n).stat().st_size for n in call["notes"]}
                        except (OSError, KeyError):
                            sizes = {}
                        # Of a long note vault_read shows only the top, and a long answer is cut: neither is a whole read. A note may have grown since.
                        whole = len(out.encode()) > min(.8 * sum(sizes.values()), NOTE_MAX * len(sizes))
                        call["whole"] = {n: size for n, size in sizes.items() if whole and size > NOTE_MAX}
                    between.append((len(out), True))
                    context.append((call, requests))
                    turn.append(call)
                    calls.append(call)
        for call, at in context:
            call["kept_for"] = requests - at
    ratio = statistics.median(measured) if len(measured) >= 20 else 2.5
    for c in calls:
        c["tokens"] = round(c["chars"] / ratio)
        c["entered"] = c["tokens"] * PRICE_WRITE / 1e6
        c["kept"] = c["tokens"] * PRICE_READ * c["kept_for"] / 1e6
        c["units"] = c["entered"] + c["kept"]
        c["waste"] = c["units"] if c["why"] in ("found nothing", "missed", "read again") else 0.0
        needed = PASSAGE * len(c["notes"])
        if not c["why"] and c.get("whole") and c["tokens"] > needed:
            c["why"], c["waste"] = "whole long note", c["units"] * (c["tokens"] - needed) / c["tokens"]
    return calls, ratio, len(measured)


def size(vaults: dict):
    """Notes and kilobytes of each vault now (archive and log apart), and its largest notes."""
    out = {}
    for name, root in vaults.items():
        if not root.is_dir():
            continue
        live, put_away = [], 0
        for p in root.rglob("*.md"):
            rel = p.relative_to(root).as_posix()
            if rel.startswith((".", "tools/")) or is_closed(rel):
                continue
            if rel.startswith(("archive/", "log/")):
                put_away += p.stat().st_size
            else:
                live.append((p.stat().st_size, rel))
        index = root / "index.md"
        try:
            kept = {line.strip() for line in (root / ".keep-as-is").read_text().splitlines() if line.strip() and not line.startswith("#")}
        except OSError:
            kept = set()
        long = [(rel, round(s / 1024, 1)) for s, rel in sorted(live, reverse=True) if s > NOTE_MAX and rel not in START_FILES]
        out[name] = {"notes": len(live), "kb": round(sum(s for s, _ in live) / 1024), "archive_and_log_kb": round(put_away / 1024),
                     "index_kb": round(index.stat().st_size / 1024, 1) if index.exists() else 0.0,
                     "over_limit": [(rel, kb) for rel, kb in long if rel not in kept],
                     "kept_over_limit": [(rel, kb) for rel, kb in long if rel in kept],
                     "largest": [(rel, round(s / 1024, 1)) for s, rel in sorted(live, reverse=True)[:5]],
                     "live": sorted(rel for _, rel in live if re.match(rf"({FOLDERS})/", rel))}
    return out


def summary(calls, ratio, measured, sizes, days):
    kinds = defaultdict(lambda: {"calls": 0, "tokens": 0, "units": 0.0, "waste": 0.0})
    waste = defaultdict(lambda: {"calls": 0, "units": 0.0})
    notes = defaultdict(lambda: {"reads": 0, "units": 0.0})
    per_day = defaultdict(lambda: {"units": 0.0, "waste": 0.0})
    who = defaultdict(float)
    for c in calls:
        k = kinds[c["kind"]]
        k["calls"] += 1
        k["tokens"] += c["tokens"]
        k["units"] += c["units"]
        k["waste"] += c["waste"]
        if c["kind"] not in LOOKUPS:
            continue
        if c["why"]:
            waste[c["why"]]["calls"] += 1
            waste[c["why"]]["units"] += c["waste"]
        for n in c["notes"][:1] if c["kind"] in ("read", "start") else []:
            notes[n]["reads"] += 1
            notes[n]["units"] += c["units"]
        per_day[c["day"]]["units"] += c["units"]
        per_day[c["day"]]["waste"] += c["waste"]
        who["agents" if c["agent"] else "main chats"] += c["units"]
    look = [c for c in calls if c["kind"] in LOOKUPS]
    total = sum(c["units"] for c in look)
    lost = sum(c["waste"] for c in look)
    ranks = Counter(c["rank"] for c in look if "rank" in c)
    opened = sum(ranks.values())
    misses = Counter(c["words"] for c in look if c["kind"] == "search" and c["why"] in ("found nothing", "missed") and c.get("words"))
    read = {n for c in look for n in c["notes"]} | {n for c in look for n in c.get("found", [])}
    unread = [rel for rel in sizes.get("vault", {}).get("live", []) if rel not in read]
    too = []
    for name, s in sizes.items():
        too += [f"TOO LONG: {name}/{rel} is {kb} KB (limit {NOTE_MAX // 1024} KB): split it by topic" for rel, kb in s["over_limit"]]
        if s["index_kb"] * 1024 > INDEX_MAX:
            too.append(f"TOO LONG: {name}/index.md is {s['index_kb']} KB, and every session reads it: shorten the lines")
    kept_long = [f"KEPT LONG: {name}/{rel} is {kb} KB, but it is kept as it is (.keep-as-is): only the person splits it"
                 for name, s in sizes.items() for rel, kb in s.get("kept_over_limit", [])]
    if total and lost / total > WASTE_MAX:
        too.append(f"TOO MUCH WASTE: {lost / total:.0%} of the look-ups (limit {WASTE_MAX:.0%})")
    if opened >= 10 and ranks.get(1, 0) / opened < FIRST_MIN:
        too.append(f"TOO OFTEN NOT FIRST: only {ranks.get(1, 0)} of {opened} notes opened after a search were ranked first: improve summary and ask lines")
    return {"days": days, "lookups": {"calls": len(look), "tokens": sum(c["tokens"] for c in look), "units": round(total, 2),
                                       "entered": round(sum(c["entered"] for c in look), 2), "kept": round(sum(c["kept"] for c in look), 2),
                                       "wasted": round(lost, 2), "per_day": round(total / days, 2)},
            "kinds": dict(kinds), "waste": dict(waste), "who": dict(who), "per_day": dict(sorted(per_day.items())),
            "costliest_notes": sorted(notes.items(), key=lambda x: -x[1]["units"])[:10],
            "opened_rank": {str(k): v for k, v in sorted(ranks.items())}, "first_share": round(ranks.get(1, 0) / opened, 2) if opened else None,
            "misses": misses.most_common(20), "not_looked_at": unread, "closed_calls": sum(c["closed"] for c in calls),
            "chars_per_token": round(ratio, 2), "measurements": measured,
            "sizes": {n: {k: v for k, v in s.items() if k != "live"} for n, s in sizes.items()}, "too": too, "kept_long": kept_long}


def report(r, misses=False):
    L = r["lookups"]
    if not L["calls"]:
        return "No vault look-ups in these days."
    out = [f"Vault look-ups on this VM, last {r['days']} days: {L['calls']} calls, {L['tokens']:,} tokens, {L['units']:.1f} units "
           f"({L['per_day']:.1f} a day). Wasted: {L['wasted']:.1f} units ({L['wasted'] / L['units'] if L['units'] else 0:.0%}).",
           f"  Of the cost, {L['entered']:.1f} is the answers entering the context, {L['kept']:.1f} is keeping them there.",
           "  " + ", ".join(f"{w} {u:.1f}" for w, u in sorted(r["who"].items(), key=lambda x: -x[1]))]
    for kind in ("start", "search", "read", "care", "write"):
        k = r["kinds"].get(kind)
        if k:
            label = {"start": "start (index, changes.py)", "care": "care (upkeep, not counted above)", "write": "write (not counted above)"}.get(kind, kind)
            out.append(f"  {label:34s} {k['calls']:5d} calls {k['tokens']:10,} tokens {k['units']:6.1f} units")
    for why, w in sorted(r["waste"].items(), key=lambda x: -x[1]["units"]):
        out.append(f"  waste: {why:16s} {w['calls']:4d} times {w['units']:6.1f} units")
    if r["first_share"] is not None:
        out.append(f"  After a search the agent opened the first note shown {r['first_share']:.0%} of the time ({r['opened_rank']}).")
    out.append("  Costliest notes: " + "; ".join(f"{n} {v['reads']}x {v['units']:.1f}" for n, v in r["costliest_notes"][:6]))
    for name, s in r["sizes"].items():
        out.append(f"{name}: {s['notes']} notes, {s['kb']} KB (archive and log {s['archive_and_log_kb']} KB), index.md {s['index_kb']} KB. "
                   "Largest: " + ", ".join(f"{rel} {kb}" for rel, kb in s["largest"][:3]))
    if r["not_looked_at"]:
        out.append(f"Not looked at in {r['days']} days ({len(r['not_looked_at'])}): " + ", ".join(r["not_looked_at"][:12]))
    long = [x for x in r["too"] if x.startswith("TOO LONG")]
    out += long[:5] + ([f"TOO LONG: {len(long) - 5} more notes (--json lists them all)"] if len(long) > 5 else [])
    out += [x for x in r["too"] if not x.startswith("TOO LONG")]
    out += r.get("kept_long", [])
    if r.get("history"):
        out.append("Units a day (waste): " + ", ".join(f"{d[5:]} {v['units']:.1f} ({v['waste']:.1f})" for d, v in list(r["history"].items())[-14:]))
    if misses and r["misses"]:
        out.append("Searches that found nothing or missed (their words):")
        out += [f"  {n}x  {w}" for w, n in r["misses"]]
    out.append(f"({r['closed_calls']} calls about a closed topic are counted, not named. One token = {r['chars_per_token']} characters, "
               f"from {r['measurements']} measurements in the transcripts.)")
    return "\n".join(out)


def keep_days(r, state: Path, today: str):
    """Add the day totals of this run to the kept ones (a day before the window keeps its old numbers) and return all."""
    try:
        kept = json.loads(state.read_text())
    except (OSError, ValueError):
        kept = {}
    sizes = r["sizes"].get("vault", {})
    for day, v in r["per_day"].items():
        kept[day] = {"units": round(v["units"], 2), "waste": round(v["waste"], 2), "size": kept.get(day, {}).get("size", {})}
    kept.setdefault(today, {"units": 0.0, "waste": 0.0, "size": {}})["size"] = {"notes": sizes.get("notes"), "kb": sizes.get("kb")}
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(kept.items())), indent=0))
    tmp.replace(state)
    return dict(sorted(kept.items()))


def main(args):
    global CLOSED
    days = int(args[args.index("--days") + 1]) if "--days" in args else 7
    home = Path.home()
    vaults = {"vault": home / "vault", "shared-vault": home / "shared-vault"}
    # The notes as they are now: the same folders agent-vault works on (AGENT_VAULT, AGENT_SHARED_VAULT).
    now_in = {"vault": Path(os.environ.get("AGENT_VAULT") or vaults["vault"]),
              "shared-vault": Path(os.environ.get("AGENT_SHARED_VAULT") or vaults["shared-vault"])}
    try:
        CLOSED = tuple(w.strip().lower() for w in (now_in["vault"] / ".closed-topics").read_text().splitlines() if w.strip() and not w.startswith("#"))
    except OSError:
        CLOSED = ()
    calls, ratio, measured = scan(days, home / ".claude/projects", vaults)
    r = summary(calls, ratio, measured, size(now_in), days)
    r["history"] = keep_days(r, home / ".local/state/vault-cost/days.json", f"{datetime.now().astimezone():%Y-%m-%d}")
    print(json.dumps(r, indent=1) if "--json" in args else report(r, misses="--misses" in args))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
