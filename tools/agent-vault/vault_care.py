#!/usr/bin/env python3
"""agent-vault care: what the nightly care of the memory has to do, found by a program. The job vault-care runs it first;
when there is nothing, no agent starts.

  agent-vault care              the list for tonight: this VM's vault, on Sundays the shared vault of all VMs too
  agent-vault care --look       the same list, but nothing is remembered and nothing is pushed
  agent-vault care --days 14    look-ups of a longer time (7 days if left out)

Only this counts as work:
  split    a note over 8 KB that agents keep reading whole, when that wastes enough for the split to pay (at most 3 a night)
  words    a search after which the agent opened a note the search had not shown, and which still does not show it
  repair   a link to a note that does not exist, a note without a header, a note nothing leads to, two notes with one name
A long note nobody reads whole is no work, nor is a note's age. Left out are notes kept as they are, closed topics, and notes
changed today (somebody may be writing them). What was on the list rests for a week, so that a thing the agent has judged
does not start it again the next night.

Commits that GitHub does not have yet are pushed here, without an agent; if that fails, the list says so. What was said in the
chats goes into this machine's own record (agent-vault said --keep), because Claude Code deletes its session files.
Exit code: 0 = there is work, 3 = none, 1 = this VM has no vault.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

SPLIT_PAYS = 0.25           # units a week wasted on one note: a split costs about 0.7 units, so it pays within a month
SPLITS, WORDS, REPAIRS = 3, 8, 12          # at most this many a night
REST_DAYS = 7
STATE = Path.home() / ".local/state/vault-care/listed.json"


def load(name: str):
    """Another file of this tool (python3 -I does not look in this folder by itself)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


def work(vault, calls: list, in_vault: str, today: date) -> dict[str, list[tuple[str, str]]]:
    """{kind: [(what it is about, the line to print)]} for one vault, the most worthwhile first."""
    tool, report, closed = load("agent_vault"), vault.check(), vault.closed()
    prefix = tool.SHARED_PREFIX if in_vault == "shared-vault" else ""
    changed_today = {note for note, _, updated in vault.listing() if updated >= today.isoformat()}
    long = {line.split(": ", 1)[0]: line.split(": ", 1)[1].split(",")[0] for line in report["long"]}

    wasted: dict[str, float] = defaultdict(float)
    for call in calls:
        if call["vault"] == in_vault and call["why"] == "whole long note":
            wasted[call["notes"][0]] += call["waste"]
    found = {"split": [], "words": [], "repair": []}
    for note, units in sorted(wasted.items(), key=lambda item: -item[1]):
        if note in long and units >= SPLIT_PAYS and note not in changed_today:
            found["split"].append((note, f"{prefix}{note}: {long[note]}, {units:.1f} units wasted on reading it whole"))

    kept, done = set(vault._listed(".keep-as-is")), set()
    for call in calls:
        words, wanted = call.get("words", ""), call.get("wanted", "")
        if call["why"] != "missed" or call.get("wanted_in") != in_vault or not words or (words.lower(), wanted) in done:
            continue
        done.add((words.lower(), wanted))
        if wanted in kept or vault._names(words + wanted, closed) or not (vault.root / wanted).is_file():
            continue
        if all(hit["note"] != wanted for hit in vault.find(words, shared=False)):
            found["words"].append((f"{words.lower()} > {wanted}", f'"{words}" did not show {prefix}{wanted}'))

    if "index.md" in long:
        found["repair"].append(("index.md", f"{prefix}index.md: {long['index.md']}, and every session reads it. Shorten or join lines with vault_edit"))
    for key, says in (("broken_links", "{} is a link to a note that does not exist"), ("no_header", "{} has no header (summary, ask, tags)"),
                      ("not_in_index", "{}: nothing leads to it from the index"), ("same_name", "{}: notes with the same name")):
        found["repair"] += [(f"{key} {line}", prefix + says.format(line)) for line in report[key] if line.split(":")[0] not in changed_today]
    return found


def rested(found: dict, listed: dict, today: date) -> dict:
    """The work without what was on the list in the last days, and no more than one night's."""
    since = (today - timedelta(days=REST_DAYS)).isoformat()
    return {kind: [(key, line) for key, line in found[kind] if listed.get(f"{kind} {key}", "") <= since][:most]
            for kind, most in (("split", SPLITS), ("words", WORDS), ("repair", REPAIRS))}


def text(found: dict) -> str:
    parts = [("split", "Split by topic: agents read these long notes whole"),
             ("words", "Everyday words that are missing in a note's ask line: a search with them did not show the note the agent then opened"),
             ("repair", "Repair")]
    return "\n\n".join(f"{title}:\n" + "\n".join(f"- {line}" for _, line in found[kind]) for kind, title in parts if found[kind])


def main(args: list[str]) -> int:
    if any(arg not in ("--look", "--days") and not arg.isdigit() for arg in args) or args[-1:] == ["--days"]:
        print(__doc__, file=sys.stderr)
        return 1
    look, days = "--look" in args, int(args[args.index("--days") + 1]) if "--days" in args else 7
    tool, cost, today = load("agent_vault"), load("vault_cost"), date.today()
    own = tool.Vault()
    if not own.root.is_dir():
        print("This VM has no vault yet.", file=sys.stderr)
        return 1
    vaults = {"vault": own, **({"shared-vault": own.shared()} if own.shared_root.is_dir() else {})}
    cost.CLOSED = own.closed()
    calls, ratio, measured = cost.scan(days, Path.home() / ".claude/projects", {name: vault.root for name, vault in vaults.items()})
    totals = cost.summary(calls, ratio, measured, cost.size({name: vault.root for name, vault in vaults.items()}), days)
    if not look:
        cost.keep_days(totals, Path.home() / ".local/state/vault-cost/days.json", today.isoformat())
        try:
            load("vault_said").keep()
        except (OSError, ValueError) as error:            # the care does not wait for it
            print(f"What was said could not be kept: {error}", file=sys.stderr)
    try:
        listed = json.loads(STATE.read_text())
    except (OSError, ValueError):
        listed = {}
    printed = []
    for name, vault in vaults.items():
        if name == "shared-vault" and today.isoweekday() != 7:
            continue
        stuck = vault.check()["not_pushed"] if look else vault.push()
        found = rested(work(vault, calls, name, today), listed, today)
        shown = text(found)
        if stuck:
            shown = "\n\n".join(filter(None, [shown, "Not on GitHub, so the only copy is on this VM (you cannot repair this: say it in your report):\n- "
                                               + "\n- ".join(stuck[:5])]))
        if shown:
            printed.append(f"## {'The shared vault of all VMs (claim it first)' if name == 'shared-vault' else 'The vault of this VM'}\n\n{shown}")
        listed.update({f"{kind} {key}": today.isoformat() for kind, rows in found.items() for key, _ in rows})
    if not printed:
        print("The memory needs no care tonight.")
        return 3
    if not look:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        new = STATE.with_suffix(".tmp")
        kept_since = (today - timedelta(days=60)).isoformat()
        new.write_text(json.dumps({key: day for key, day in sorted(listed.items()) if day > kept_since}, indent=0, ensure_ascii=False))
        new.replace(STATE)
    looked = totals["lookups"]
    over = sum(len(size["over_limit"]) for size in totals["sizes"].values())
    print(f"Look-ups of the last {days} days: {looked['units']:.1f} units, {looked['wasted'] / looked['units'] if looked['units'] else 0:.0%} wasted. "
          f"Notes over the limit: {over}.\n\n" + "\n\n".join(printed))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
