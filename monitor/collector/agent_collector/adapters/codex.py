"""Codex CLI session logs ("rollouts").

Checked against Codex CLI 0.177.1 and logs written by earlier versions.

  ~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<session id>.jsonl   one session (thread)
  ~/.codex/session_index.jsonl                                      {id, thread_name}: titles

One JSON object per line: {timestamp, type, payload, ordinal}. The ones used here:

  session_meta        id, cwd, git, cli_version; for a subagent also parent_thread_id
  turn_context        model, cwd
  response_item       payload.type "message" (role user / assistant / developer),
                      "custom_tool_call" and "function_call" with their "..._output"
  event_msg           payload.type task_started, task_complete, turn_aborted,
                      token_count (also carries the subscription's rate limits)
  token_usage_record  the token usage of one model request (newer versions)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..records import Batch, one_line, parse_ts

AGENT = "codex"

_SESSION_ID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
# Text the harness puts into the conversation as a "user" message.
_INJECTED = ("<environment_context", "<user_instructions", "<user_shell_command", "<turn_aborted",
             "<subagent_notification", "<system_reminder", "<permissions", "<collaboration_mode")
_MAX_OPEN_TOOLS = 64


def normalize_usage(usage) -> dict:
    """Codex counts cached prompt tokens as part of input_tokens; here they are apart."""
    usage = usage if isinstance(usage, dict) else {}

    def number(key):
        value = usage.get(key)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    cached = number("cached_input_tokens")
    return {
        "input": max(0, number("input_tokens") - cached),
        "cache_read": cached,
        "cache_write": number("cache_write_input_tokens"),
        "output": number("output_tokens"),
        "reasoning": number("reasoning_output_tokens"),
    }


def _texts(content) -> list[str]:
    found = []
    if isinstance(content, str):
        return [content]
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("text"), str):
            found.append(block["text"])
        elif block.get("type") in ("input_image", "output_image", "image"):
            found.append("[image]")
    return found


def tool_summary(name: str, arguments) -> str:
    """One line that says what a tool call does, e.g. "exec: npm test"."""
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            return one_line(f"{name}: {arguments}") if arguments.strip() else name
        arguments = parsed
    if isinstance(arguments, dict):
        command = arguments.get("command") or arguments.get("cmd")
        if isinstance(command, list):
            command = " ".join(str(part) for part in command)
        detail = command if isinstance(command, str) else next(
            (arguments.get(k) for k in ("message", "prompt", "task", "query", "name", "path")
             if isinstance(arguments.get(k), str)), None)
        if detail is None:
            detail = next((v for v in arguments.values() if isinstance(v, str)), None)
        if isinstance(detail, str) and detail.strip():
            return one_line(f"{name}: {detail}")
    return name


def _limits(rate_limits, ts) -> dict | None:
    if not isinstance(rate_limits, dict):
        return None
    snapshot = {"ts": ts, "plan": rate_limits.get("plan_type")}
    for window in ("primary", "secondary"):
        data = rate_limits.get(window)
        if isinstance(data, dict) and isinstance(data.get("used_percent"), (int, float)):
            snapshot[window] = {
                "used_percent": data["used_percent"],
                "window_minutes": data.get("window_minutes"),
                "resets_at": parse_ts(data.get("resets_at")),
            }
    return snapshot if "primary" in snapshot or "secondary" in snapshot else None


class CodexAdapter:
    name = AGENT

    def __init__(self):
        self._titles: dict[str, str] = {}
        self._titles_signature = None
        self._titles_sent: dict[str, str] = {}

    def discover(self, home: Path):
        root = home / ".codex/sessions"
        if root.is_dir():
            yield from root.glob("*/*/*/rollout-*.jsonl")

    def new_state(self, path: Path) -> dict:
        found = _SESSION_ID.search(path.stem)
        return {"session": found.group(1) if found else path.stem}

    def parse(self, records, state: dict) -> Batch:
        batch = Batch(AGENT)
        sid = state["session"]
        session = batch.session(sid)
        open_tools = state.setdefault("open_tools", {})
        active = False

        def event(key, seq, ts, kind, summary, body=None, **extra):
            record = {"session": sid, "key": key, "seq": seq, "ts": ts, "kind": kind, "summary": summary}
            if body is not None:
                record["body"] = body
            record.update(extra)
            batch.events.append(record)

        def remember(field, value):
            if isinstance(value, str) and value and state.get(field) != value:
                state[field] = session[field] = value

        for offset, rec in records:
            if not isinstance(rec, dict):
                continue
            kind = rec.get("type")
            raw_payload = rec.get("payload")
            payload: dict = raw_payload if isinstance(raw_payload, dict) else {}
            ts = parse_ts(rec.get("timestamp")) or parse_ts(state.get("last_ts"))
            if ts is None:
                continue
            state["last_ts"] = ts.isoformat()
            ordinal = rec.get("ordinal")
            key = f"{sid}:{ordinal}" if isinstance(ordinal, int) else f"{sid}@{offset}"
            seq = offset * 64
            sub = payload.get("type")

            if kind == "session_meta":
                # A forked or resumed thread starts with the metadata of the thread it
                # came from. Only this file's own counts.
                if payload.get("id") not in (None, sid):
                    continue
                started = parse_ts(payload.get("timestamp")) or ts
                if not state.get("started_at"):
                    state["started_at"] = started.isoformat()
                    session["started_at"] = started
                remember("cwd", payload.get("cwd"))
                remember("client_version", payload.get("cli_version"))
                if isinstance(payload.get("git"), dict):
                    remember("git_branch", payload["git"].get("branch"))
                parent = payload.get("parent_thread_id")
                if not state.get("announced"):
                    state["announced"] = True
                    session["parent"] = parent if isinstance(parent, str) else None
                    if isinstance(parent, str):
                        subagent = {"name": payload.get("agent_nickname"), "type": payload.get("agent_path")}
                        session["subagent"] = {k: v for k, v in subagent.items() if isinstance(v, str) and v}
                        if isinstance(payload.get("agent_nickname"), str):
                            session["title"] = payload["agent_nickname"]
                continue

            if kind == "turn_context":
                remember("model", payload.get("model"))
                remember("cwd", payload.get("cwd"))
                continue

            if kind == "token_usage_record":
                state["has_usage_records"] = True
                model = payload.get("model") if isinstance(payload.get("model"), str) else state.get("model")
                batch.usage.append({"session": sid, "key": str(payload.get("response_id") or key), "ts": ts,
                                    "model": model, **normalize_usage(payload.get("usage"))})
                if isinstance(payload.get("thread_token_usage"), dict):
                    session["tokens"] = normalize_usage(payload["thread_token_usage"])
                continue

            if kind == "event_msg":
                if sub == "task_started":
                    state["turn_open"] = True
                elif sub == "task_complete":
                    state["turn_open"] = False
                    open_tools.clear()
                elif sub == "turn_aborted":
                    state["turn_open"] = False
                    open_tools.clear()
                    event(key, seq, ts, "status", one_line(f"Turn aborted: {payload.get('reason') or 'unknown reason'}"))
                elif sub in ("error", "stream_error"):
                    text = payload.get("message") if isinstance(payload.get("message"), str) else str(sub)
                    event(key, seq, ts, "error", one_line(text), text)
                elif sub == "token_count":
                    limits = _limits(payload.get("rate_limits"), ts)
                    if limits:
                        batch.limits = limits
                    self._token_count(batch, state, sid, key, ts, payload.get("info"), session)
                else:
                    continue
                active = True
                session["last_event_at"] = ts
                continue

            if kind != "response_item":
                continue

            if sub == "message":
                role = payload.get("role")
                texts = _texts(payload.get("content"))
                if role == "user":
                    text = "\n".join(t for t in texts if not t.lstrip().startswith(_INJECTED)).strip()
                    if not text:
                        continue
                    summary = one_line(text)
                    event(key, seq, ts, "prompt", summary, text)
                    session["last_prompt"] = summary
                    if not state.get("has_prompt"):
                        state["has_prompt"] = True
                        session["first_prompt"] = summary
                    state["turn_open"] = True
                elif role == "assistant":
                    text = "\n".join(texts).strip()
                    if not text:
                        continue
                    extra = {"phase": payload["phase"]} if isinstance(payload.get("phase"), str) else {}
                    event(key, seq, ts, "message", one_line(text), text, **extra)
                    session["last_message"] = one_line(text)
                else:
                    continue
            elif sub in ("custom_tool_call", "function_call", "local_shell_call"):
                name = str(payload.get("name") or ("shell" if sub == "local_shell_call" else "tool"))
                arguments = payload.get("input", payload.get("arguments", payload.get("action")))
                summary = tool_summary(name, arguments)
                call_id = payload.get("call_id") or payload.get("id")
                event(key, seq, ts, "tool_call", summary, tool={
                    "id": call_id, "name": name,
                    "input": arguments if isinstance(arguments, str)
                    else json.dumps(arguments, indent=2, ensure_ascii=False, default=str)})
                session["last_action"] = summary
                if call_id:
                    open_tools[call_id] = {"name": name, "ts": ts.isoformat()}
                    while len(open_tools) > _MAX_OPEN_TOOLS:
                        open_tools.pop(next(iter(open_tools)))
            elif isinstance(sub, str) and sub.endswith("_output"):
                call = open_tools.pop(payload.get("call_id"), None) or {}
                output = payload.get("output")
                body = "\n".join(_texts(output)) if isinstance(output, (list, str)) else (
                    "" if output is None else json.dumps(output, ensure_ascii=False, default=str))
                event(key, seq, ts, "tool_result", one_line(body) or "(no output)", body,
                      tool={"id": payload.get("call_id"), "name": call.get("name")})
            else:
                continue
            active = True
            session["last_event_at"] = ts
            if not state.get("started_at"):
                state["started_at"] = ts.isoformat()
                session["started_at"] = ts

        if active:
            session["turn_open"] = bool(state.get("turn_open"))
            oldest = next(iter(open_tools.values()), None)
            session["pending_tool"] = {"name": oldest["name"], "since": parse_ts(oldest["ts"])} if oldest else None
        if len(session) == 1:
            del batch.sessions[sid]
        return batch

    @staticmethod
    def _token_count(batch: Batch, state: dict, sid: str, key: str, ts, info, session: dict) -> None:
        """Usage from the running total, for logs without token_usage_record lines."""
        if state.get("has_usage_records") or not isinstance(info, dict):
            return
        total = info.get("total_token_usage")
        if not isinstance(total, dict):
            return
        now = normalize_usage(total)
        before = state.get("total")
        state["total"] = now
        session["tokens"] = dict(now)
        delta = {k: now[k] - (before or {}).get(k, 0) for k in now}
        if any(v < 0 for v in delta.values()):
            # The total went down: it was reset. The last request's own numbers still hold.
            delta = normalize_usage(info.get("last_token_usage"))
        if any(delta.values()):
            batch.usage.append({"session": sid, "key": key, "ts": ts, "model": state.get("model"), **delta})

    # ---------------------------------------------------------------- titles

    def refresh(self, home: Path, sessions) -> Batch | None:
        """Titles live in an index file of their own, written after the first prompt."""
        index = home / ".codex/session_index.jsonl"
        try:
            stat = index.stat()
        except OSError:
            return None
        signature = (stat.st_mtime_ns, stat.st_size)
        if signature != self._titles_signature:
            titles = {}
            try:
                with index.open(errors="replace") as stream:
                    for line in stream:
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(entry, dict) and isinstance(entry.get("thread_name"), str) and entry.get("id"):
                            titles[str(entry["id"])] = entry["thread_name"]
            except OSError:
                return None
            self._titles, self._titles_signature = titles, signature
        batch = Batch(AGENT)
        for sid in sessions:
            title = self._titles.get(sid)
            if title and self._titles_sent.get(sid) != title:
                batch.session(sid)["title"] = title
        return None if batch.empty() else batch

    def refreshed(self, batch: Batch) -> None:
        for sid, record in batch.sessions.items():
            self._titles_sent[sid] = record.get("title")
