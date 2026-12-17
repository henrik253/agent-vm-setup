"""What an agent session is doing right now, worked out from what the collector stored.

No agent reports its state. This is a judgement from three things: whether the last turn
is still open, whether a tool call is waiting for its result, and whether the agent's
process still runs in the VM. The web app shows it as an estimate, not as a fact.

States:

  working   the turn is open and something happened recently
  blocked   a tool call has had no result for a while: a long command, or the agent is
            waiting for you to approve it. The log does not say which.
  waiting   the agent is waiting for you: its turn ended, or it asked you a question
  quiet     the turn is open, but nothing has happened for some minutes
  ended     the agent's process is gone, or the session has been silent for very long
  offline   the VM's collector does not report, so nothing current is known
"""

from __future__ import annotations

from datetime import datetime, timedelta

BLOCKED_AFTER = 60          # seconds a tool call may run before it counts as blocked
QUIET_AFTER = 180           # seconds without any step in an open turn
ENDED_AFTER = 12 * 3600     # used only when the process list says nothing
OFFLINE_AFTER = 60          # seconds without a heartbeat from a VM's collector

# Tools whose call means "the agent asked the person something".
_ASKING = ("askuserquestion", "exitplanmode", "request_user_input")

STATES = ("working", "blocked", "waiting", "quiet", "ended", "offline")


def vm_online(vm: dict | None, now: datetime) -> bool:
    seen = (vm or {}).get("seen_at")
    return isinstance(seen, datetime) and (now - seen).total_seconds() < OFFLINE_AFTER


def session_status(session: dict, now: datetime, alive: bool | None = None, online: bool = True) -> dict:
    """{"state", "label", "since"} for a session document.

    alive: whether the agent's process runs (None if the process list cannot tell).
    online: whether the VM's collector currently reports.
    """
    last = session.get("last_event_at")
    last = last if isinstance(last, datetime) else None
    idle = (now - last).total_seconds() if last else None
    pending = session.get("pending_tool") if isinstance(session.get("pending_tool"), dict) else None

    def result(state: str, label: str, since=None) -> dict:
        return {"state": state, "label": label, "since": since or last}

    if not online:
        return result("offline", "collector offline")
    if alive is False:
        return result("ended", "ended")

    if session.get("turn_open"):
        if pending:
            since = pending.get("since") if isinstance(pending.get("since"), datetime) else last
            name = str(pending.get("name") or "tool")
            if name.lower().startswith(_ASKING):
                return result("waiting", "asked you a question", since)
            if since and (now - since).total_seconds() >= BLOCKED_AFTER:
                return result("blocked", f"{name} running, or waiting for approval", since)
            return result("working", f"running {name}", since)
        if idle is not None and idle < QUIET_AFTER:
            return result("working", "working")
        if alive is None and idle is not None and idle >= ENDED_AFTER:
            return result("ended", "ended")
        return result("quiet", "no activity")

    if alive or (alive is None and idle is not None and idle < ENDED_AFTER):
        return result("waiting", "waiting for you")
    return result("ended", "ended")


def alive_sessions(sessions: list[dict], procs: list[dict] | None) -> dict[str, bool | None]:
    """Which sessions still have a process: {session _id: True, False or None}.

    The process list names an agent and its working directory, not a session. So for
    each agent and directory, the most recently active sessions are taken to be the
    ones that run: as many as there are processes. A subagent lives as long as its
    parent. None for every session if the VM reports no process list at all.
    """
    if procs is None:
        return {s["_id"]: None for s in sessions}
    by_agent: dict[str, list] = {}
    for proc in procs:
        by_agent.setdefault(str(proc.get("agent")), []).append(proc.get("cwd"))

    alive: dict[str, bool | None] = {}
    top_level = [s for s in sessions if not s.get("parent")]
    floor = datetime.min.replace(tzinfo=None)

    def recency(session):
        last = session.get("last_event_at")
        return last.replace(tzinfo=None) if isinstance(last, datetime) else floor

    for agent in {s.get("agent") for s in top_level}:
        mine = sorted((s for s in top_level if s.get("agent") == agent), key=recency, reverse=True)
        directories = list(by_agent.get(str(agent), []))
        # First the sessions whose directory matches a process, then, for processes
        # whose directory matched nothing (the agent changed directory), the most recent.
        for session in mine:
            if session.get("cwd") in directories:
                directories.remove(session.get("cwd"))
                alive[session["_id"]] = True
        for session in mine:
            if session["_id"] in alive:
                continue
            if directories:
                directories.pop()
                alive[session["_id"]] = True
            else:
                alive[session["_id"]] = False
    for session in sessions:
        if session.get("parent"):
            alive[session["_id"]] = alive.get(session["parent"], False)
    return alive


def recent_enough(session: dict, now: datetime, hours: float) -> bool:
    last = session.get("last_event_at")
    return isinstance(last, datetime) and now - last < timedelta(hours=hours)
