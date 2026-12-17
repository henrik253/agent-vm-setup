"""The normalized records every adapter produces, and their database form.

An adapter knows one agent's log format and nothing about the VM or the database. It
fills a Batch with plain dicts:

  session  {"session": ID, plus any of: parent, cwd, git_branch, title, model,
            started_at, last_event_at, last_prompt, last_action, turn_open,
            pending_tool, tokens, subagent, client_version}
  event    {"session": ID, "key": unique within the agent, "seq": order within the
            session, "ts", "kind", "summary", optional "body", "tool", "phase"}
  usage    {"session": ID, "key": unique within the agent, "ts", "model",
            "input", "output", "cache_read", "cache_write", "reasoning"}

`to_documents` turns a Batch into database operations. Every document gets an `_id`
built from the VM, the agent and the record's key, so storing the same record twice
changes nothing. That is what makes re-reading a log after a crash harmless.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

KINDS = ("prompt", "message", "tool_call", "tool_result", "subagent", "status", "error")

# input: prompt tokens that were not served from the cache. cache_read / cache_write:
# prompt tokens read from or written to the cache. output: everything the model wrote.
# reasoning: the part of output that was reasoning, where the agent reports it.
TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")

SUMMARY_CHARS = 200


@dataclass
class Batch:
    agent: str
    sessions: dict[str, dict] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)
    # Latest subscription-limit snapshot the agent reported, if any: {"ts": ..., ...}
    limits: dict | None = None

    def session(self, session_id: str) -> dict:
        """The (partial) session record for session_id, created on first use."""
        return self.sessions.setdefault(session_id, {"session": session_id})

    def empty(self) -> bool:
        return not (self.sessions or self.events or self.usage or self.limits)


def parse_ts(value) -> datetime | None:
    """An aware UTC datetime from an ISO string or a Unix timestamp; None if unusable."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if value > 1e11:  # milliseconds
            value /= 1000
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def one_line(text, limit: int = SUMMARY_CHARS) -> str:
    """The first non-empty line of text, whitespace collapsed, cut to limit."""
    if not isinstance(text, str):
        return ""
    for line in text.splitlines():
        line = " ".join(line.split())
        if line:
            return line if len(line) <= limit else line[: limit - 1] + "…"
    return ""


def zero_tokens() -> dict:
    return dict.fromkeys(TOKEN_FIELDS, 0)


def to_documents(batch: Batch, vm: str) -> dict:
    """Database operations for a batch, as plain data.

    Returns {"sessions": [...], "events": [...], "usage": [...]} where each entry is
    {"_id": ..., then the update operators to apply with upsert}.
    """
    agent = batch.agent

    def doc_id(key: str) -> str:
        return f"{vm}:{agent}:{key}"

    sessions = []
    for record in batch.sessions.values():
        fields = {k: v for k, v in record.items() if k != "session"}
        started = fields.pop("started_at", None)
        last = fields.pop("last_event_at", None)
        if "parent" in fields:
            fields["parent"] = doc_id(fields["parent"]) if fields["parent"] else None
        update = {
            "_id": doc_id(record["session"]),
            "$setOnInsert": {"vm": vm, "agent": agent, "session": record["session"]},
        }
        if fields:
            update["$set"] = fields
        # $min / $max instead of $set: replaying an old part of a log must not move a
        # session's start forward or its last activity back.
        if started:
            update["$min"] = {"started_at": started}
        if last:
            update["$max"] = {"last_event_at": last}
        sessions.append(update)

    events = []
    for record in batch.events:
        fields = {k: v for k, v in record.items() if k not in ("key", "session")}
        fields.update(vm=vm, agent=agent, session=doc_id(record["session"]))
        # Insert only: an event never changes once it is in the log.
        events.append({"_id": doc_id(record["key"]), "$setOnInsert": fields})

    usage = []
    for record in batch.usage:
        tokens = {k: int(record.get(k) or 0) for k in TOKEN_FIELDS}
        fixed = {
            "vm": vm, "agent": agent, "session": doc_id(record["session"]),
            "ts": record["ts"], "model": record.get("model"),
        }
        # $max: Claude Code repeats a request's usage on several log lines, and the
        # numbers can only grow while the reply is still being written.
        usage.append({"_id": doc_id(record["key"]), "$setOnInsert": fixed, "$max": tokens})

    return {"sessions": sessions, "events": events, "usage": usage}
