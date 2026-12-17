"""Where the records go: the monitor's database, or standard output for a dry run.

A sink has three methods. Each either succeeds or raises; the runner only moves its
read positions forward after `write` succeeded, so a failed write is simply repeated.

  write(vm, batches)             session, event and usage records
  heartbeat(vm, info)            "this VM's collector is alive", with the process list
  limits(vm, agent, snapshot)    an agent's subscription limits, if newer than stored
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime

from .records import TOKEN_FIELDS, Batch, to_documents

DATABASE = "agents_monitor"


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class PrintSink:
    """Prints every database operation as one JSON line. Stores nothing."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdout

    def _emit(self, collection: str, doc: dict) -> None:
        print(json.dumps({"collection": collection, **doc}, ensure_ascii=False, default=_json_default),
              file=self.stream)

    def write(self, vm: str, batches: list[Batch]) -> None:
        for batch in batches:
            for collection, docs in to_documents(batch, vm).items():
                for doc in docs:
                    self._emit(collection, doc)

    def heartbeat(self, vm: str, info: dict) -> None:
        self._emit("vms", {"_id": vm, "$set": info})

    def limits(self, vm: str, agent: str, snapshot: dict) -> None:
        self._emit("vms", {"_id": vm, "$set": {f"limits.{agent}": snapshot}})


class SummarySink:
    """Counts instead of storing: one line per session when `report` is called."""

    def __init__(self):
        self.sessions: dict[str, dict] = {}
        self.usage_ids: dict[str, dict] = {}

    def write(self, vm: str, batches: list[Batch]) -> None:
        for batch in batches:
            docs = to_documents(batch, vm)
            for doc in docs["sessions"]:
                entry = self.sessions.setdefault(doc["_id"], {"kinds": Counter()})
                entry.update(doc.get("$set", {}))
                for operator in ("$min", "$max"):
                    entry.update(doc.get(operator, {}))
            for doc in docs["events"]:
                entry = self.sessions.setdefault(doc["$setOnInsert"]["session"], {"kinds": Counter()})
                entry["kinds"][doc["$setOnInsert"]["kind"]] += 1
            for doc in docs["usage"]:
                # Same rule as the database: one document per id, the largest numbers win.
                stored = self.usage_ids.setdefault(doc["_id"], {"session": doc["$setOnInsert"]["session"],
                                                               **dict.fromkeys(TOKEN_FIELDS, 0)})
                for field in TOKEN_FIELDS:
                    stored[field] = max(stored[field], doc["$max"][field])

    def heartbeat(self, vm: str, info: dict) -> None:
        pass

    def limits(self, vm: str, agent: str, snapshot: dict) -> None:
        pass

    def report(self, stream=None) -> None:
        stream = stream or sys.stdout
        per_session: dict[str, Counter] = {}
        for doc in self.usage_ids.values():
            per_session.setdefault(doc["session"], Counter()).update({f: doc[f] for f in TOKEN_FIELDS})
        total = Counter()
        row = "{:<52} {:>4} {:>4} {:>5} {:>5} {:>9} {:>9} {:>11} {:>9}  {}"
        print(row.format("session", "prm", "msg", "call", "res", "input", "output", "cache_read", "cache_wr",
                         "title / last prompt"), file=stream)
        for session_id in sorted(self.sessions, key=lambda s: str(self.sessions[s].get("last_event_at") or "")):
            entry, used = self.sessions[session_id], per_session.get(session_id, Counter())
            total.update(used)
            kinds = entry["kinds"]
            label = entry.get("title") or entry.get("last_prompt") or entry.get("first_prompt") or ""
            if entry.get("parent"):
                label = "↳ " + label
            print(row.format(session_id[-52:], kinds["prompt"], kinds["message"], kinds["tool_call"],
                             kinds["tool_result"], used["input"], used["output"], used["cache_read"],
                             used["cache_write"], str(label)[:60]), file=stream)
            # The session's own running total must agree with the sum of its requests.
            stored = entry.get("tokens")
            if stored and any(stored.get(f, 0) != used[f] for f in ("input", "output", "cache_read", "cache_write")):
                print(f"    !! session total differs from the sum of its requests: {stored}", file=stream)
        print(row.format(f"{len(self.sessions)} sessions", "", "", "", "", total["input"], total["output"],
                         total["cache_read"], total["cache_write"], ""), file=stream)


class MongoSink:
    """Stores into the monitor's database through this VM's login."""

    def __init__(self, uri: str, database: str = DATABASE):
        # Imported here, so that everything else in the collector works without it.
        from pymongo import MongoClient, UpdateOne

        self._update = UpdateOne
        self.client = MongoClient(uri, serverSelectionTimeoutMS=5000, appname="agent-collector", tz_aware=True)
        self.db = self.client[database]

    def write(self, vm: str, batches: list[Batch]) -> None:
        operations: dict[str, list] = {"sessions": [], "events": [], "usage": []}
        for batch in batches:
            for collection, docs in to_documents(batch, vm).items():
                for doc in docs:
                    doc_id = doc.pop("_id")
                    operations[collection].append(self._update({"_id": doc_id}, doc, upsert=True))
        for collection, ops in operations.items():
            for start in range(0, len(ops), 1000):
                self.db[collection].bulk_write(ops[start:start + 1000], ordered=False)

    def heartbeat(self, vm: str, info: dict) -> None:
        # The database stamps the time. The server on the host compares it with its own
        # clock, and a VM whose clock is off must not look offline because of that.
        info = {key: value for key, value in info.items() if key != "seen_at"}
        self.db.vms.update_one({"_id": vm}, {"$set": info, "$currentDate": {"seen_at": True},
                                             "$setOnInsert": {"vm": vm}}, upsert=True)

    def limits(self, vm: str, agent: str, snapshot: dict) -> None:
        field = f"limits.{agent}"
        # The VM's document may not exist yet: limits can arrive before the first heartbeat.
        self.db.vms.update_one({"_id": vm}, {"$setOnInsert": {"vm": vm}}, upsert=True)
        # Never replace a newer snapshot with an older one: after a restart the collector
        # may read old parts of a log again.
        self.db.vms.update_one(
            {"_id": vm, "$or": [{f"{field}.ts": {"$lt": snapshot["ts"]}}, {f"{field}.ts": {"$exists": False}}]},
            {"$set": {field: snapshot}})

    def close(self) -> None:
        self.client.close()
