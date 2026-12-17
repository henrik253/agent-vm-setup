"""Claude Code session logs.

Checked against Claude Code 2.1.350.

  ~/.claude/projects/<project>/<session>.jsonl                        one session
  ~/.claude/projects/<project>/<session>/subagents/**/agent-<id>.jsonl  one subagent,
      with agent-<id>.meta.json next to it (type, description, the parent's tool call)

One JSON object per line. The ones used here:

  type "user"       message.content is the prompt (a string, or text blocks) or the
                    results of tool calls (tool_result blocks)
  type "assistant"  one line per content block of a reply: text, tool_use or thinking.
                    Every line of one reply repeats message.id and message.usage.
  type "system"     subtype turn_duration ends a turn, compact_boundary marks a
                    compaction
  type "ai-title"   the session's generated title
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..records import Batch, one_line, parse_ts, zero_tokens

AGENT = "claude-code"

# A reply that stopped for one of these is not the end of the turn.
_OPEN_STOPS = (None, "tool_use", "pause_turn")
_RECENT_MESSAGES = 32
_MAX_OPEN_TOOLS = 64

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>\s*", re.S)
_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_BASH_INPUT = re.compile(r"<bash-input>(.*?)</bash-input>", re.S)
_TASK_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.S)
# Output of the user's own slash and shell commands, and notes the harness adds.
_NOT_A_PROMPT = ("<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>",
                 "<bash-stdout>", "<bash-stderr>")
_USAGE_FIELDS = (("input", "input_tokens"), ("output", "output_tokens"),
                 ("cache_read", "cache_read_input_tokens"), ("cache_write", "cache_creation_input_tokens"))


def _relative(path, cwd) -> str:
    if not isinstance(path, str):
        return ""
    if isinstance(cwd, str) and cwd and path.startswith(cwd.rstrip("/") + "/"):
        return path[len(cwd.rstrip("/")) + 1:]
    return path


def tool_summary(name: str, tool_input, cwd=None) -> str:
    """One line that says what a tool call does, e.g. "Bash: npm test"."""
    args = tool_input if isinstance(tool_input, dict) else {}
    if name == "Bash":
        detail = args.get("command")
    elif name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit"):
        return one_line(f"{name} {_relative(args.get('file_path') or args.get('notebook_path'), cwd)}")
    elif name in ("Grep", "Glob"):
        return one_line(f"{name} {args.get('pattern') or ''}")
    elif name in ("Agent", "Task"):
        kind = args.get("subagent_type")
        return one_line(f"{name}{f' ({kind})' if kind else ''}: {args.get('description') or args.get('prompt') or ''}")
    elif name == "AskUserQuestion":
        questions = args.get("questions")
        first = questions[0] if isinstance(questions, list) and questions else {}
        detail = first.get("question") if isinstance(first, dict) else None
    elif name.startswith("mcp__"):
        parts = name.split("__")
        return one_line(f"{parts[1]}: {parts[2]}") if len(parts) >= 3 else name
    else:
        detail = next((args.get(k) for k in ("query", "url", "skill", "description", "prompt", "path")
                       if isinstance(args.get(k), str)), None)
        if detail is None:
            detail = next((v for v in args.values() if isinstance(v, str)), None)
    return one_line(f"{name}: {detail}") if isinstance(detail, str) and detail.strip() else name


def _flatten(content) -> str:
    """Text of a tool result, or of a prompt given as blocks. Images become a marker."""
    if isinstance(content, str):
        return content
    parts = []
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif block.get("type"):
                    parts.append(f"[{block['type']}]")
    return "\n".join(parts)


def classify_prompt(text: str):
    """What a piece of user text is: (kind, summary, body), or None to leave it out."""
    text = _REMINDER.sub("", text).strip()
    if not text or text.startswith(_NOT_A_PROMPT):
        return None
    if text.startswith("[Request interrupted"):
        return "status", "Interrupted by user", None
    if text.startswith("<task-notification>"):
        summary = _TASK_SUMMARY.search(text)
        return "status", one_line(summary.group(1)) if summary else "Background task finished", text
    if text.startswith("<command-"):
        command = _COMMAND.search(text)
        if command:
            args = _COMMAND_ARGS.search(text)
            line = f"{command.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
            return "prompt", line, line
        return None
    if text.startswith("<bash-input>"):
        command = _BASH_INPUT.search(text)
        line = "! " + (command.group(1).strip() if command else "")
        return "prompt", line, line
    return "prompt", one_line(text), text


class ClaudeAdapter:
    name = AGENT

    def discover(self, home: Path):
        root = home / ".claude/projects"
        if not root.is_dir():
            return
        for project in root.iterdir():
            if not project.is_dir():
                continue
            for entry in project.iterdir():
                if entry.suffix == ".jsonl":
                    yield entry
                elif (entry / "subagents").is_dir():
                    yield from (entry / "subagents").rglob("agent-*.jsonl")

    def new_state(self, path: Path) -> dict:
        state = {"session": path.stem, "parent": None}
        parts = path.parts
        if "subagents" in parts:
            at = len(parts) - 1 - parts[::-1].index("subagents")
            state["parent"] = parts[at - 1]
            subagent = {}
            try:
                meta = json.loads(path.with_suffix(".meta.json").read_text())
                subagent = {"type": meta.get("agentType"), "description": meta.get("description"),
                            "tool_use_id": meta.get("toolUseId")}
            except (OSError, ValueError, AttributeError):
                pass
            state["subagent"] = {k: v for k, v in subagent.items() if v}
        return state

    def parse(self, records, state: dict) -> Batch:
        batch = Batch(AGENT)
        sid = state["session"]
        session = batch.session(sid)
        open_tools = state.setdefault("open_tools", {})
        is_subagent = bool(state.get("parent"))
        active = False

        def event(key, seq, ts, kind, summary, body=None, **extra):
            record = {"session": sid, "key": key, "seq": seq, "ts": ts, "kind": kind, "summary": summary}
            if body is not None:
                record["body"] = body
            record.update(extra)
            batch.events.append(record)

        def prompt(text, key, seq, ts):
            found = classify_prompt(text)
            if not found:
                return
            kind, summary, body = found
            event(key, seq, ts, kind, summary, body)
            if summary == "Interrupted by user":
                state["turn_open"] = False
                open_tools.clear()
                return
            state["turn_open"] = True
            if kind == "prompt":
                session["last_prompt"] = summary
                if not state.get("has_prompt"):
                    state["has_prompt"] = True
                    session["first_prompt"] = summary

        for offset, rec in records:
            if not isinstance(rec, dict):
                continue
            kind = rec.get("type")
            if kind == "ai-title":
                if isinstance(rec.get("aiTitle"), str) and not is_subagent:
                    session["title"] = rec["aiTitle"]
                continue
            if kind not in ("user", "assistant", "system"):
                continue
            # Older versions wrote a subagent's lines into the parent's file as well.
            if rec.get("isSidechain") and not is_subagent:
                continue

            ts = parse_ts(rec.get("timestamp")) or parse_ts(state.get("last_ts"))
            if ts is None:
                continue
            state["last_ts"] = ts.isoformat()
            if not state.get("started_at"):
                state["started_at"] = ts.isoformat()
                session["started_at"] = ts
            session["last_event_at"] = ts
            active = True
            for field, source in (("cwd", "cwd"), ("git_branch", "gitBranch"), ("client_version", "version")):
                value = rec.get(source)
                if isinstance(value, str) and value and state.get(field) != value:
                    state[field] = session[field] = value

            base = rec.get("uuid") or f"{sid}@{offset}"
            seq = offset * 64
            raw_message = rec.get("message")
            message: dict = raw_message if isinstance(raw_message, dict) else {}
            content = message.get("content")

            if kind == "system":
                if rec.get("subtype") == "turn_duration":
                    state["turn_open"] = False
                    open_tools.clear()
                elif rec.get("subtype") == "compact_boundary":
                    event(base, seq, ts, "status", "Context compacted")
                elif rec.get("level") == "error":
                    event(base, seq, ts, "error", one_line(rec.get("content")) or str(rec.get("subtype")),
                          rec.get("content") if isinstance(rec.get("content"), str) else None)

            elif kind == "user":
                if rec.get("isMeta"):
                    continue
                if rec.get("isCompactSummary"):
                    event(base, seq, ts, "status", "Summary of the conversation so far", _flatten(content))
                    continue
                if isinstance(content, str):
                    prompt(content, base, seq, ts)
                    continue
                blocks = content if isinstance(content, list) else []
                texts = []
                for index, block in enumerate(blocks):
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_result":
                        call = open_tools.pop(block.get("tool_use_id"), None) or {}
                        body = _flatten(block.get("content"))
                        tool = {"id": block.get("tool_use_id"), "name": call.get("name")}
                        if block.get("is_error"):
                            tool["is_error"] = True
                        event(f"{base}:{index}", seq + min(index, 63), ts, "tool_result",
                              one_line(body) or "(no output)", body, tool=tool)
                    elif block.get("type") == "text":
                        texts.append(str(block.get("text") or ""))
                    elif block.get("type") == "image":
                        texts.append("[image]")
                if texts:
                    prompt("\n".join(texts), base, seq, ts)

            else:  # assistant
                model = message.get("model")
                synthetic = model == "<synthetic>"
                if isinstance(model, str) and not synthetic and state.get("model") != model:
                    state["model"] = session["model"] = model
                for index, block in enumerate(content if isinstance(content, list) else []):
                    if not isinstance(block, dict):
                        continue
                    key, block_seq = f"{base}:{index}", seq + min(index, 63)
                    if block.get("type") == "text":
                        text = str(block.get("text") or "")
                        if text.strip():
                            event(key, block_seq, ts, "error" if synthetic else "message", one_line(text), text)
                            session["last_message"] = one_line(text)
                    elif block.get("type") == "tool_use":
                        name = str(block.get("name") or "tool")
                        summary = tool_summary(name, block.get("input"), state.get("cwd"))
                        event(key, block_seq, ts, "tool_call", summary,
                              tool={"id": block.get("id"), "name": name,
                                    "input": json.dumps(block.get("input"), indent=2, ensure_ascii=False, default=str)})
                        session["last_action"] = summary
                        if block.get("id"):
                            open_tools[block["id"]] = {"name": name, "ts": ts.isoformat()}
                            while len(open_tools) > _MAX_OPEN_TOOLS:
                                open_tools.pop(next(iter(open_tools)))
                if not synthetic:
                    self._usage(batch, state, sid, ts, message)
                state["turn_open"] = message.get("stop_reason") in _OPEN_STOPS

        if active and not state.get("announced"):
            # Sent with the first real line, so a file without any creates no session.
            state["announced"] = True
            session["parent"] = state.get("parent")
            if state.get("subagent"):
                session["subagent"] = state["subagent"]
                if state["subagent"].get("description"):
                    session["title"] = state["subagent"]["description"]
        if active:
            session["turn_open"] = bool(state.get("turn_open"))
            oldest = next(iter(open_tools.values()), None)
            session["pending_tool"] = {"name": oldest["name"], "since": parse_ts(oldest["ts"])} if oldest else None
            if "tokens" in state:
                session["tokens"] = dict(state["tokens"])
        if len(session) == 1:
            del batch.sessions[sid]
        return batch

    @staticmethod
    def _usage(batch: Batch, state: dict, sid: str, ts, message: dict) -> None:
        usage, message_id = message.get("usage"), message.get("id")
        if not isinstance(usage, dict) or not message_id:
            return
        # The lines of one reply all carry its usage. Count each reply once, with the
        # largest numbers seen for it. Only the latest replies are remembered: their
        # lines sit next to each other in the log.
        recent = state.setdefault("recent", {})
        before = recent.get(message_id)
        now = [int(usage.get(source) or 0) for _, source in _USAGE_FIELDS]
        best = [max(a, b) for a, b in zip(before or [0] * len(now), now)]
        if before == best:
            return
        totals = state.setdefault("tokens", zero_tokens())
        for (field, _), old, new in zip(_USAGE_FIELDS, before or [0] * len(now), best):
            totals[field] += new - old
        recent.pop(message_id, None)
        recent[message_id] = best
        while len(recent) > _RECENT_MESSAGES:
            recent.pop(next(iter(recent)))
        batch.usage.append({"session": sid, "key": message_id, "ts": ts, "model": message.get("model"),
                            **dict(zip((f for f, _ in _USAGE_FIELDS), best))})
