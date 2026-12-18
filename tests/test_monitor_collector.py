import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "monitor/collector"))

from agent_collector import inventory, procs  # noqa: E402
from agent_collector.__main__ import database_login, login_watch  # noqa: E402
from agent_collector.adapters.claude import ClaudeAdapter, classify_prompt, tool_summary  # noqa: E402
from agent_collector.adapters.codex import CodexAdapter, normalize_usage  # noqa: E402
from agent_collector.records import Batch, parse_ts, to_documents  # noqa: E402
from agent_collector.redact import MARK, Redactor, clean_batch, clip, local_secrets  # noqa: E402
from agent_collector.runner import Collector, read_lines  # noqa: E402
from agent_collector.store import PrintSink, SummarySink  # noqa: E402

SESSION = "11111111-2222-3333-4444-555555555555"
CODEX_SESSION = "01a267e0-b5e3-7a31-a12a-7b8fbfa711ed"


def numbered(records):
    """What the runner hands to an adapter: (byte offset of the line, decoded JSON)."""
    return [(index * 100, record) for index, record in enumerate(records)]


# ----------------------------------------------------------------- synthetic Claude Code log

def cc_user(content, n, **extra):
    return {"type": "user", "uuid": f"u{n}", "timestamp": f"2026-12-16T10:00:{n:02d}.000Z",
            "cwd": "/home/agent/project", "gitBranch": "main", "version": "2.1.350",
            "message": {"role": "user", "content": content}, **extra}


def cc_assistant(block, n, message_id, stop="tool_use", usage=None, model="claude-fable-5-2", **extra):
    usage = usage or {"input_tokens": 10, "output_tokens": 50, "cache_read_input_tokens": 1000,
                      "cache_creation_input_tokens": 200}
    return {"type": "assistant", "uuid": f"a{n}", "timestamp": f"2026-12-16T10:00:{n:02d}.000Z",
            "cwd": "/home/agent/project", "gitBranch": "main", "version": "2.1.350",
            "message": {"id": message_id, "role": "assistant", "model": model, "stop_reason": stop,
                        "content": [block], "usage": usage}, **extra}


def cc_turn():
    """A prompt, a reply of three blocks (one request), a tool result, and the final answer."""
    return [
        cc_user("Run the tests <system-reminder>ignore me</system-reminder>", 1),
        cc_assistant({"type": "thinking", "thinking": "hm"}, 2, "msg_1"),
        cc_assistant({"type": "text", "text": "I will run them."}, 3, "msg_1"),
        cc_assistant({"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "npm test"}}, 4, "msg_1"),
        cc_user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": "12 passing\nall good"}], 5),
        cc_assistant({"type": "text", "text": "All 12 tests pass."}, 6, "msg_2", stop="end_turn"),
        {"type": "ai-title", "aiTitle": "Run the test suite", "sessionId": SESSION},
    ]


class ClaudeAdapterTests(unittest.TestCase):
    def parse(self, records, state=None):
        state = state if state is not None else {"session": SESSION, "parent": None}
        return ClaudeAdapter().parse(numbered(records), state), state

    def test_a_turn_becomes_prompt_message_call_result_message(self):
        batch, state = self.parse(cc_turn())
        self.assertEqual([e["kind"] for e in batch.events],
                         ["prompt", "message", "tool_call", "tool_result", "message"])
        prompt, _, call, result, answer = batch.events
        self.assertEqual(prompt["summary"], "Run the tests")
        self.assertNotIn("system-reminder", prompt["body"])
        self.assertEqual(call["summary"], "Bash: npm test")
        self.assertEqual(call["tool"]["name"], "Bash")
        self.assertEqual(result["tool"], {"id": "toolu_1", "name": "Bash"})
        self.assertEqual(result["summary"], "12 passing")
        self.assertEqual(answer["summary"], "All 12 tests pass.")
        session = batch.sessions[SESSION]
        self.assertEqual(session["title"], "Run the test suite")
        self.assertEqual(session["cwd"], "/home/agent/project")
        self.assertEqual(session["model"], "claude-fable-5-2")
        self.assertEqual(session["last_prompt"], "Run the tests")
        self.assertEqual(session["last_action"], "Bash: npm test")
        self.assertFalse(session["turn_open"])
        self.assertIsNone(session["pending_tool"])
        self.assertEqual(session["started_at"], parse_ts("2026-12-16T10:00:01Z"))
        self.assertEqual(session["last_event_at"], parse_ts("2026-12-16T10:00:06Z"))

    def test_usage_is_counted_once_per_request_not_once_per_line(self):
        batch, _ = self.parse(cc_turn())
        # msg_1 spans three lines that all repeat its usage; msg_2 has one line.
        self.assertEqual([u["key"] for u in batch.usage], ["msg_1", "msg_2"])
        self.assertEqual(batch.sessions[SESSION]["tokens"],
                         {"input": 20, "output": 100, "cache_read": 2000, "cache_write": 400, "reasoning": 0})

    def test_usage_that_grows_while_a_reply_is_written_ends_at_the_largest_value(self):
        grow = dict(input_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        records = [
            cc_assistant({"type": "text", "text": "a"}, 1, "msg_1", usage={**grow, "output_tokens": 5}),
            cc_assistant({"type": "text", "text": "b"}, 2, "msg_1", usage={**grow, "output_tokens": 40}),
        ]
        batch, _ = self.parse(records)
        self.assertEqual(batch.sessions[SESSION]["tokens"]["output"], 40)
        # Both records share one id; the database keeps the larger numbers ($max).
        self.assertEqual({u["key"] for u in batch.usage}, {"msg_1"})
        self.assertEqual(max(u["output"] for u in batch.usage), 40)

    def test_reading_in_two_parts_gives_the_same_as_reading_at_once(self):
        records = cc_turn()
        whole, _ = self.parse(records)
        state = {"session": SESSION, "parent": None}
        adapter, lines = ClaudeAdapter(), numbered(records)
        first, second = adapter.parse(lines[:3], state), adapter.parse(lines[3:], state)
        self.assertEqual([e["key"] for e in first.events + second.events], [e["key"] for e in whole.events])
        self.assertEqual(second.sessions[SESSION]["tokens"], whole.sessions[SESSION]["tokens"])
        # msg_1's lines were split over both parts and are still one request.
        self.assertEqual(sum(u["output"] for u in {u["key"]: u for u in first.usage + second.usage}.values()), 100)

    def test_an_unanswered_tool_call_is_reported_as_pending(self):
        batch, _ = self.parse(cc_turn()[:4])
        session = batch.sessions[SESSION]
        self.assertTrue(session["turn_open"])
        self.assertEqual(session["pending_tool"], {"name": "Bash", "since": parse_ts("2026-12-16T10:00:04Z")})

    def test_harness_text_is_not_a_prompt(self):
        records = [
            cc_user("<system-reminder>context</system-reminder>", 1, isMeta=True),
            cc_user("<local-command-stdout>done</local-command-stdout>", 2),
            cc_user("<command-name>/clear</command-name><command-args></command-args>", 3),
            cc_user([{"type": "text", "text": "[Request interrupted by user]"}], 4),
            cc_user("summary text", 5, isCompactSummary=True),
        ]
        batch, _ = self.parse(records)
        self.assertEqual([(e["kind"], e["summary"]) for e in batch.events], [
            ("prompt", "/clear"), ("status", "Interrupted by user"), ("status", "Summary of the conversation so far")])
        self.assertFalse(batch.sessions[SESSION]["turn_open"])

    def test_synthetic_replies_carry_no_usage(self):
        batch, _ = self.parse([cc_assistant({"type": "text", "text": "API Error: overloaded"}, 1, "msg_x",
                                            stop="stop_sequence", model="<synthetic>")])
        self.assertEqual(batch.usage, [])
        self.assertEqual(batch.events[0]["kind"], "error")
        self.assertNotIn("model", batch.sessions[SESSION])

    def test_subagent_file_becomes_a_session_with_its_parent(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / ".claude/projects/-home-agent-project" / SESSION / "subagents"
            folder.mkdir(parents=True)
            log = folder / "agent-abc123.jsonl"
            log.write_text("")
            (folder / "agent-abc123.meta.json").write_text(json.dumps(
                {"agentType": "Explore", "description": "Find the config loader", "toolUseId": "toolu_9"}))
            adapter = ClaudeAdapter()
            self.assertIn(log, list(adapter.discover(Path(temp))))
            state = adapter.new_state(log)
            self.assertEqual((state["session"], state["parent"]), ("agent-abc123", SESSION))
            batch = adapter.parse(numbered([cc_user("Find the config loader", 1, isSidechain=True)]), state)
        session = batch.sessions["agent-abc123"]
        self.assertEqual(session["parent"], SESSION)
        self.assertEqual(session["subagent"], {"type": "Explore", "description": "Find the config loader",
                                               "tool_use_id": "toolu_9"})
        self.assertEqual(session["title"], "Find the config loader")
        self.assertEqual(len(batch.events), 1)

    def test_sidechain_lines_in_a_main_log_are_left_to_the_subagent_file(self):
        batch, _ = self.parse([cc_user("subagent task", 1, isSidechain=True)])
        self.assertTrue(batch.empty())

    def test_tool_summaries(self):
        self.assertEqual(tool_summary("Edit", {"file_path": "/home/agent/project/src/app.ts"}, "/home/agent/project"),
                         "Edit src/app.ts")
        self.assertEqual(tool_summary("Agent", {"subagent_type": "Explore", "description": "Map the API"}),
                         "Agent (Explore): Map the API")
        self.assertEqual(tool_summary("mcp__github__create_issue", {"title": "x"}), "github: create_issue")
        self.assertEqual(tool_summary("AskUserQuestion", {"questions": [{"question": "Which port?"}]}),
                         "AskUserQuestion: Which port?")
        self.assertEqual(tool_summary("Mystery", None), "Mystery")

    def test_classify_prompt(self):
        self.assertIsNone(classify_prompt("<system-reminder>only this</system-reminder>"))
        self.assertEqual(classify_prompt("<bash-input>ls -la</bash-input>")[:2], ("prompt", "! ls -la"))
        self.assertEqual(classify_prompt("<task-notification><summary>Agent finished</summary></task-notification>")[:2],
                         ("status", "Agent finished"))


# ----------------------------------------------------------------- synthetic Codex log

def cx(kind, payload, n):
    return {"timestamp": f"2026-12-11T19:31:{n:02d}.000Z", "type": kind, "payload": payload, "ordinal": n}


def cx_usage(inp, cached, out, reasoning=0):
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
            "output_tokens": out, "reasoning_output_tokens": reasoning, "total_tokens": inp + out}


LIMITS = {"plan_type": "plus", "primary": {"used_percent": 12.5, "window_minutes": 300, "resets_at": 1797057155},
          "secondary": {"used_percent": 3.0, "window_minutes": 10080, "resets_at": 1797637902}}


def cx_turn(with_usage_records=True):
    records = [
        cx("session_meta", {"id": CODEX_SESSION, "cwd": "/home/agent/repo", "cli_version": "0.177.1",
                            "git": {"branch": "main"}, "timestamp": "2026-12-11T19:31:00.000Z",
                            "thread_source": "user"}, 0),
        cx("event_msg", {"type": "task_started"}, 1),
        cx("response_item", {"type": "message", "role": "developer",
                             "content": [{"type": "input_text", "text": "<permissions>...</permissions>"}]}, 2),
        cx("response_item", {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "<environment_context>cwd</environment_context>"}]}, 3),
        cx("turn_context", {"model": "gpt-6-codex", "cwd": "/home/agent/repo"}, 4),
        cx("response_item", {"type": "message", "role": "user",
                             "content": [{"type": "input_text", "text": "Fix the failing build"}]}, 5),
        cx("response_item", {"type": "reasoning", "summary": []}, 6),
        cx("response_item", {"type": "message", "role": "assistant", "phase": "commentary",
                             "content": [{"type": "output_text", "text": "Looking at the build."}]}, 7),
        cx("response_item", {"type": "custom_tool_call", "name": "exec", "call_id": "call_1",
                             "input": "make build\n"}, 8),
    ]
    if with_usage_records:
        records.append(cx("token_usage_record", {"response_id": "resp_1", "model": "gpt-6-codex",
                                                 "usage": cx_usage(1000, 800, 50, 10),
                                                 "thread_token_usage": cx_usage(1000, 800, 50, 10)}, 9))
    records += [
        cx("response_item", {"type": "custom_tool_call_output", "call_id": "call_1",
                             "output": [{"type": "input_text", "text": "build ok"}]}, 10),
        cx("event_msg", {"type": "token_count", "info": {"total_token_usage": cx_usage(1000, 800, 50, 10),
                                                         "last_token_usage": cx_usage(1000, 800, 50, 10)},
                         "rate_limits": LIMITS}, 11),
        cx("response_item", {"type": "function_call", "name": "spawn_agent", "call_id": "call_2",
                             "arguments": json.dumps({"message": "Check the linter"})}, 12),
    ]
    return records


class CodexAdapterTests(unittest.TestCase):
    def parse(self, records, state=None):
        state = state if state is not None else {"session": CODEX_SESSION}
        return CodexAdapter().parse(numbered(records), state), state

    def test_a_turn_becomes_prompt_message_call_result(self):
        batch, _ = self.parse(cx_turn())
        self.assertEqual([(e["kind"], e["summary"]) for e in batch.events], [
            ("prompt", "Fix the failing build"), ("message", "Looking at the build."),
            ("tool_call", "exec: make build"), ("tool_result", "build ok"),
            ("tool_call", "spawn_agent: Check the linter")])
        self.assertEqual(batch.events[1]["phase"], "commentary")
        self.assertEqual(batch.events[0]["key"], f"{CODEX_SESSION}:5")
        session = batch.sessions[CODEX_SESSION]
        self.assertEqual((session["cwd"], session["model"], session["git_branch"], session["client_version"]),
                         ("/home/agent/repo", "gpt-6-codex", "main", "0.177.1"))
        self.assertIsNone(session["parent"])
        self.assertTrue(session["turn_open"])
        self.assertEqual(session["pending_tool"]["name"], "spawn_agent")
        self.assertEqual(session["started_at"], parse_ts("2026-12-11T19:31:00Z"))

    def test_usage_record_is_split_into_fresh_and_cached_input(self):
        batch, _ = self.parse(cx_turn())
        self.assertEqual(len(batch.usage), 1)  # the token_count next to it is not counted again
        self.assertEqual({k: batch.usage[0][k] for k in ("key", "model", "input", "cache_read", "output", "reasoning")},
                         {"key": "resp_1", "model": "gpt-6-codex", "input": 200, "cache_read": 800, "output": 50,
                          "reasoning": 10})
        self.assertEqual(batch.sessions[CODEX_SESSION]["tokens"]["cache_read"], 800)

    def test_without_usage_records_the_running_total_is_differenced(self):
        records = cx_turn(with_usage_records=False) + [
            cx("event_msg", {"type": "token_count", "info": {"total_token_usage": cx_usage(2500, 2000, 120),
                                                             "last_token_usage": cx_usage(1500, 1200, 70)}}, 13),
            cx("event_msg", {"type": "token_count", "info": None, "rate_limits": LIMITS}, 14),
            # The total starts over (after a compaction, say): the last request's numbers count.
            cx("event_msg", {"type": "token_count", "info": {"total_token_usage": cx_usage(300, 0, 20),
                                                             "last_token_usage": cx_usage(300, 0, 20)}}, 15),
        ]
        batch, _ = self.parse(records)
        self.assertEqual([(u["input"], u["cache_read"], u["output"]) for u in batch.usage],
                         [(200, 800, 50), (300, 1200, 70), (300, 0, 20)])

    def test_rate_limits_are_reported(self):
        batch, _ = self.parse(cx_turn())
        self.assertEqual(batch.limits["plan"], "plus")
        self.assertEqual(batch.limits["primary"]["used_percent"], 12.5)
        self.assertEqual(batch.limits["secondary"]["window_minutes"], 10080)
        self.assertEqual(batch.limits["primary"]["resets_at"], parse_ts(1797057155))

    def test_end_of_turn_and_abort(self):
        batch, _ = self.parse(cx_turn() + [cx("event_msg", {"type": "task_complete"}, 20)])
        self.assertFalse(batch.sessions[CODEX_SESSION]["turn_open"])
        self.assertIsNone(batch.sessions[CODEX_SESSION]["pending_tool"])
        batch, _ = self.parse(cx_turn() + [cx("event_msg", {"type": "turn_aborted", "reason": "interrupted"}, 20)])
        self.assertEqual(batch.events[-1]["summary"], "Turn aborted: interrupted")
        self.assertFalse(batch.sessions[CODEX_SESSION]["turn_open"])

    def test_subagent_thread_names_its_parent(self):
        meta = cx("session_meta", {"id": CODEX_SESSION, "cwd": "/r", "thread_source": "subagent",
                                   "parent_thread_id": "parent-thread", "agent_nickname": "linter",
                                   "agent_path": "root/linter"}, 0)
        other = cx("session_meta", {"id": "some-other-thread", "cwd": "/elsewhere"}, 1)
        batch, _ = self.parse([meta, other])
        session = batch.sessions[CODEX_SESSION]
        self.assertEqual((session["parent"], session["title"], session["cwd"]), ("parent-thread", "linter", "/r"))
        self.assertEqual(session["subagent"], {"name": "linter", "type": "root/linter"})

    def test_session_id_comes_from_the_file_name(self):
        path = Path(f"/x/.codex/sessions/2026/12/11/rollout-2026-12-11T19-31-49-{CODEX_SESSION}.jsonl")
        self.assertEqual(CodexAdapter().new_state(path), {"session": CODEX_SESSION})

    def test_titles_come_from_the_index_and_are_sent_once(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / ".codex").mkdir()
            (home / ".codex/session_index.jsonl").write_text(
                json.dumps({"id": CODEX_SESSION, "thread_name": "Fix the build"}) + "\n"
                + json.dumps({"id": "untracked", "thread_name": "Other"}) + "\nnot json\n")
            adapter = CodexAdapter()
            batch = adapter.refresh(home, [CODEX_SESSION])
            self.assertEqual(batch.sessions, {CODEX_SESSION: {"session": CODEX_SESSION, "title": "Fix the build"}})
            # Until the runner confirms it was stored, it is offered again.
            self.assertIsNotNone(adapter.refresh(home, [CODEX_SESSION]))
            adapter.refreshed(batch)
            self.assertIsNone(adapter.refresh(home, [CODEX_SESSION]))

    def test_normalize_usage_tolerates_garbage(self):
        self.assertEqual(normalize_usage(None)["input"], 0)
        self.assertEqual(normalize_usage({"input_tokens": "many", "cached_input_tokens": 5})["input"], 0)


# ----------------------------------------------------------------- database form

class DocumentTests(unittest.TestCase):
    def test_ids_carry_vm_and_agent_and_replays_cannot_move_times(self):
        batch = Batch("claude-code")
        ts = parse_ts("2026-12-16T10:00:00Z")
        batch.session("s1").update(parent="s0", title="T", started_at=ts, last_event_at=ts)
        batch.events.append({"session": "s1", "key": "e1", "seq": 1, "ts": ts, "kind": "prompt", "summary": "hi"})
        batch.usage.append({"session": "s1", "key": "m1", "ts": ts, "model": "m", "input": 1, "output": 2})
        docs = to_documents(batch, "agent-vm1")
        session, event, usage = docs["sessions"][0], docs["events"][0], docs["usage"][0]
        self.assertEqual(session["_id"], "agent-vm1:claude-code:s1")
        self.assertEqual(session["$set"], {"parent": "agent-vm1:claude-code:s0", "title": "T"})
        self.assertEqual((session["$min"], session["$max"]), ({"started_at": ts}, {"last_event_at": ts}))
        self.assertEqual(event["_id"], "agent-vm1:claude-code:e1")
        self.assertEqual(event["$setOnInsert"]["session"], "agent-vm1:claude-code:s1")
        self.assertNotIn("key", event["$setOnInsert"])
        self.assertEqual(usage["$max"], {"input": 1, "output": 2, "cache_read": 0, "cache_write": 0, "reasoning": 0})

    def test_parse_ts(self):
        self.assertEqual(parse_ts("2026-12-16T10:00:00.500Z").isoformat(), "2026-12-16T10:00:00.500000+00:00")
        self.assertEqual(parse_ts(1797057155), parse_ts(1797057155000))  # seconds and milliseconds
        for bad in (None, "", "yesterday", True, {}):
            self.assertIsNone(parse_ts(bad))


# ----------------------------------------------------------------- redaction

class RedactionTests(unittest.TestCase):
    def test_known_secret_shapes_are_blanked(self):
        redact = Redactor().text
        cases = {
            "mongodb://agent-vm1:Sup3rSecretPw@192.168.122.1:27017/agents": "Sup3rSecretPw",
            "export CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-AAAAAAAAAAAAAAAAAAAAAAAA": "sk-ant-oat01",
            "GH_TOKEN='ghp_abcdefghijklmnopqrstuvwxyz0123456789'": "ghp_",
            "curl -H 'Authorization: Bearer abc.def.ghi-jkl' https://x": "abc.def.ghi-jkl",
            '{"refresh_token": "rt_1234567890abcdef"}': "rt_1234567890abcdef",
            "MONGO_ADMIN_PW=0123456789abcdef0123456789abcdef": "0123456789abcdef",
            "id_token eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl": "eyJhbGci",
            "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaA==\n-----END OPENSSH PRIVATE KEY-----": "b3BlbnNzaA",
        }
        for text, secret in cases.items():
            with self.subTest(text=text[:30]):
                cleaned = redact(text)
                self.assertNotIn(secret, cleaned)
                self.assertIn("REDACTED", cleaned)

    def test_ordinary_code_and_numbers_stay_readable(self):
        redact = Redactor().text
        for text in ("token = get_token(request)", "max_tokens: 200000", "input_tokens=368998",
                     "password = os.environ['DB_PASSWORD']", "git clone https://github.com/henrik253/agent-vm-setup.git",
                     "TOKEN=$OTHER_TOKEN", '{"input_tokens": 368998}'):
            with self.subTest(text=text):
                self.assertEqual(redact(text), text)

    def test_this_vms_own_secrets_are_blanked_wherever_they_appear(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / ".config/agent-vm").mkdir(parents=True)
            (home / ".config/agent-vm/db.env").write_text(
                "AGENT_DB_URI=mongodb://agent-vm1:PlainLookingPassword@192.168.122.1:27017/agents?authSource=admin\n")
            (home / ".codex").mkdir()
            (home / ".codex/auth.json").write_text(json.dumps({"tokens": {"refresh_token": "opaque-refresh-value-123"}}))
            (home / ".claude").mkdir()
            (home / ".claude/settings.json").write_text(json.dumps(
                {"env": {"CLAUDE_CODE_OAUTH_TOKEN": "odd-shaped-claude-token", "EDITOR": "vim-is-not-secret"}}))
            secrets = local_secrets(home)
        self.assertLessEqual({"PlainLookingPassword", "opaque-refresh-value-123", "odd-shaped-claude-token"}, secrets)
        self.assertNotIn("vim-is-not-secret", secrets)
        cleaned = Redactor(secrets).text("the pw is PlainLookingPassword and opaque-refresh-value-123")
        self.assertEqual(cleaned, f"the pw is {MARK} and {MARK}")

    def test_missing_credential_files_are_no_error(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(local_secrets(Path(temp)), set())

    def test_clip_keeps_start_and_end(self):
        text, cut = clip("A" * 6000 + "B" * 6000, limit=1000)
        self.assertTrue(cut)
        self.assertTrue(text.startswith("A" * 750) and text.endswith("B" * 250))
        self.assertIn("11000 characters cut", text)
        self.assertEqual(clip("short", limit=1000), ("short", False))

    def test_clean_batch_covers_bodies_tool_inputs_and_session_fields(self):
        batch = Batch("codex")
        secret = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
        batch.session("s").update(last_prompt=f"use {secret}", title="plain")
        batch.events.append({"session": "s", "key": "k", "seq": 0, "ts": None, "kind": "tool_call",
                             "summary": f"exec: echo {secret}", "body": "x" * 20000,
                             "tool": {"name": "exec", "input": f"echo {secret}"}})
        clean_batch(batch, Redactor())
        event = batch.events[0]
        self.assertNotIn(secret, json.dumps(event) + json.dumps(batch.sessions))
        self.assertTrue(event["truncated"])
        self.assertLess(len(event["body"]), 8200)


# ----------------------------------------------------------------- the loop

class RecordingSink:
    def __init__(self):
        self.ids, self.writes, self.fail, self.limit_calls, self.heartbeats = [], 0, False, [], []

    def write(self, vm, batches):
        if self.fail:
            raise ConnectionError("database away")
        self.writes += 1
        for batch in batches:
            docs = to_documents(batch, vm)
            self.ids += [doc["_id"] for doc in docs["events"] + docs["usage"]]

    def heartbeat(self, vm, info):
        self.heartbeats.append((vm, info))

    def limits(self, vm, agent, snapshot):
        self.limit_calls.append((vm, agent, snapshot))


class Clock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.project = self.home / ".claude/projects/-home-agent-project"
        self.project.mkdir(parents=True)
        self.log = self.project / f"{SESSION}.jsonl"
        self.state = self.home / ".local/state/agent-monitor/state.json"
        self.sink = RecordingSink()
        self.clock = Clock()

    def collector(self, **options):
        return Collector(self.home, self.sink, "agent-vm1", state_path=self.state, clock=self.clock, **options)

    def append(self, records, path=None):
        with (path or self.log).open("a") as stream:
            for record in records:
                stream.write(json.dumps(record) + "\n")

    def test_new_lines_are_stored_once(self):
        records = cc_turn()
        self.append(records[:4])
        collector = self.collector()
        self.assertEqual(collector.poll()["events"], 3)
        self.assertEqual(collector.poll()["events"], 0)
        self.append(records[4:])
        self.assertEqual(collector.poll()["events"], 2)
        self.assertEqual(len(self.sink.ids), len(set(self.sink.ids)))
        self.assertEqual(self.sink.writes, 2)

    def test_a_line_still_being_written_waits_for_its_newline(self):
        whole = json.dumps(cc_user("hello there", 1))
        self.log.write_text(whole[:40])
        collector = self.collector()
        self.assertEqual(collector.poll()["events"], 0)
        with self.log.open("a") as stream:
            stream.write(whole[40:] + "\n")
        self.assertEqual(collector.poll()["events"], 1)

    def test_failed_storing_is_repeated_and_nothing_is_lost_or_doubled(self):
        self.append(cc_turn())
        collector = self.collector()
        self.sink.fail = True
        with self.assertRaises(ConnectionError):
            collector.poll()
        self.assertFalse(self.state.exists())
        self.sink.fail = False
        self.assertEqual(collector.poll()["events"], 5)
        self.assertEqual(collector.poll()["events"], 0)

    def test_restart_continues_where_it_stopped(self):
        records = cc_turn()
        self.append(records[:4])
        self.collector().poll()
        self.append(records[4:])
        restarted = self.collector()
        self.assertEqual(restarted.poll()["events"], 2)
        # The pending tool call was remembered across the restart, so the result knows its tool.
        self.assertEqual(len(self.sink.ids), len(set(self.sink.ids)))

    def test_lost_state_reads_again_and_produces_the_same_ids(self):
        self.append(cc_turn())
        self.collector().poll()
        first = sorted(self.sink.ids)
        self.state.unlink()
        self.sink.ids = []
        self.collector().poll()
        self.assertEqual(sorted(self.sink.ids), first)

    def test_unreadable_state_file_is_survived(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text("{not json")
        self.append(cc_turn())
        with self.assertLogs("agent_collector", level="WARNING"):
            collector = self.collector()
        self.assertEqual(collector.poll()["events"], 5)

    def test_a_replaced_log_is_read_from_its_start(self):
        self.append(cc_turn())
        collector = self.collector()
        collector.poll()
        self.log.unlink()
        self.append([cc_user("a new beginning", 9)])
        self.clock.now += 60
        self.assertEqual(collector.poll()["events"], 1)

    def test_sessions_older_than_the_backfill_are_left_alone(self):
        self.append(cc_turn())
        old = time.time() - 10 * 86400
        os.utime(self.log, (old, old))
        collector = self.collector(backfill_days=7)
        self.assertEqual(collector.poll()["events"], 0)
        self.assertEqual(self.collector(backfill_days=30).poll()["events"], 5)

    def test_new_session_files_are_found_on_the_next_full_look(self):
        collector = self.collector()
        collector.poll()
        self.append(cc_turn())
        self.assertEqual(collector.poll()["events"], 0)  # too soon for a new listing
        self.clock.now += 11
        self.assertEqual(collector.poll()["events"], 5)

    def test_bad_lines_do_not_stop_the_rest(self):
        with self.log.open("w") as stream:
            stream.write("this is not json\n")
            stream.write(json.dumps(["a", "list"]) + "\n")
            stream.write(json.dumps(cc_user("still works", 1)) + "\n")
        self.assertEqual(self.collector().poll()["events"], 1)

    def test_codex_limits_and_titles_reach_the_sink(self):
        folder = self.home / ".codex/sessions/2026/12/11"
        folder.mkdir(parents=True)
        self.append(cx_turn(), folder / f"rollout-2026-12-11T19-31-49-{CODEX_SESSION}.jsonl")
        (self.home / ".codex/session_index.jsonl").write_text(
            json.dumps({"id": CODEX_SESSION, "thread_name": "Fix the build"}) + "\n")
        collector = self.collector(backfill_days=3650)
        collector.poll()
        self.assertEqual([(vm, agent) for vm, agent, _ in self.sink.limit_calls], [("agent-vm1", "codex")])
        self.assertIn(f"agent-vm1:codex:{CODEX_SESSION}:5", self.sink.ids)
        writes = self.sink.writes
        collector.poll()
        self.assertEqual(self.sink.writes, writes)  # the title is not sent a second time

    def test_secrets_never_reach_the_sink(self):
        (self.home / ".config/agent-vm").mkdir(parents=True)
        (self.home / ".config/agent-vm/db.env").write_text(
            "AGENT_DB_URI=mongodb://agent-vm1:PlainLookingPassword@192.168.122.1:27017/agents\n")
        self.append([cc_user("my db password is PlainLookingPassword", 1)])
        stream = io.StringIO()
        Collector(self.home, PrintSink(stream), "agent-vm1", clock=self.clock).poll()
        self.assertIn("my db password is", stream.getvalue())
        self.assertNotIn("PlainLookingPassword", stream.getvalue())

    def test_heartbeat_names_the_collector_and_is_rate_limited(self):
        collector = self.collector()
        collector.heartbeat()
        collector.heartbeat()
        self.assertEqual(len(self.sink.heartbeats), 1)
        vm, info = self.sink.heartbeats[0]
        self.assertEqual(vm, "agent-vm1")
        self.assertEqual(info["agents"], ["claude-code", "codex"])
        self.assertIn("collector", info)
        self.clock.now += 16
        collector.heartbeat()
        self.assertEqual(len(self.sink.heartbeats), 2)

    def test_summary_sink_reports_totals(self):
        self.append(cc_turn())
        sink = SummarySink()
        Collector(self.home, sink, "agent-vm1", clock=self.clock).poll()
        stream = io.StringIO()
        sink.report(stream)
        self.assertIn("Run the test suite", stream.getvalue())
        self.assertNotIn("!!", stream.getvalue())

    def test_read_lines_reports_offsets_and_skips_the_unfinished_tail(self):
        path = self.home / "x.jsonl"
        path.write_bytes(b"one\n\ntwo\nthr")
        self.assertEqual(read_lines(path, 0), ([(0, b"one\n"), (5, b"two\n")], 9))
        self.assertEqual(read_lines(path, 9), ([], 9))
        # A line longer than the read limit is still returned whole.
        path.write_bytes(b"x" * 50 + b"\nshort\n")
        self.assertEqual(read_lines(path, 0, limit=8)[0][0], (0, b"x" * 50 + b"\n"))


# ----------------------------------------------------------------- processes, login

class ProcessTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(procs.classify(["claude"], "claude"), "claude-code")
        self.assertEqual(procs.classify(["/home/a/.local/bin/claude", "--resume"], "claude"), "claude-code")
        self.assertEqual(procs.classify(["node", "/home/a/.nvm/versions/node/v24/bin/codex"], "node"), "codex")
        self.assertEqual(procs.classify(["/usr/lib/codex/codex", "exec"], "codex"), "codex")
        self.assertEqual(procs.classify(["python3", "/home/a/.local/bin/hermes", "gateway"], "python3"), "hermes")
        self.assertEqual(procs.classify(["/usr/share/antigravity/antigravity"], "antigravity"), "antigravity")
        self.assertIsNone(procs.classify(["/usr/share/antigravity/antigravity", "--type=renderer"], "antigravity"))
        self.assertIsNone(procs.classify(["bash", "-c", "claude --version | cat"], "bash"))
        self.assertIsNone(procs.classify([], "kworker/0:1"))

    def test_running_agents_reads_proc_and_keeps_the_outermost_process(self):
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)

            def process(pid, ppid, argv, comm, cwd="/home/agent/project"):
                folder = proc / str(pid)
                folder.mkdir()
                (folder / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")
                (folder / "comm").write_text(comm + "\n")
                (folder / "stat").write_text(f"{pid} ({comm}) S {ppid} 1 1 0 -1")
                os.symlink(cwd, folder / "cwd")

            process(100, 1, ["node", "/usr/bin/codex"], "node")
            process(101, 100, ["/usr/lib/codex/codex"], "codex")      # started by 100: same agent
            process(200, 1, ["claude"], "claude", cwd="/home/agent/other")
            process(300, 1, ["bash"], "bash")
            (proc / "meminfo").write_text("MemTotal:  8000000 kB\nMemAvailable:  2048000 kB\n")
            (proc / "not-a-pid").mkdir()
            self.assertEqual(procs.running_agents(proc), [
                {"agent": "codex", "pid": 100, "cwd": "/home/agent/project"},
                {"agent": "claude-code", "pid": 200, "cwd": "/home/agent/other"}])
            self.assertEqual(procs.system_load(proc)["mem"], {"total_mb": 7812, "available_mb": 2000})

    def test_without_proc_the_answer_is_unknown_not_none_running(self):
        self.assertIsNone(procs.running_agents(Path("/nonexistent-proc")))


class LoginTests(unittest.TestCase):
    def test_vm_name_is_the_database_login(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / ".config/agent-vm").mkdir(parents=True)
            uri = "mongodb://agent-vm1:pw@192.168.122.1:27017/agents?authSource=admin&directConnection=true"
            (home / ".config/agent-vm/db.env").write_text(f"AGENT_DB_URI={uri}\n")
            self.assertEqual(database_login(home), (uri, "agent-vm1"))

    def test_missing_login_names_the_host_command_and_shows_no_traceback(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(SystemExit) as raised:
                database_login(Path(temp))
            self.assertIn("setup-host-db.sh --add-vm", str(raised.exception))

    def test_a_renewed_login_is_noticed(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            path = home / ".config/agent-vm/db.env"
            path.parent.mkdir(parents=True)
            path.write_text("AGENT_DB_URI=mongodb://agent-vm1:old@192.168.122.1:27017/agents\n")
            changed = login_watch(home)
            self.assertFalse(changed())
            self.assertFalse(changed())
            path.write_text("AGENT_DB_URI=mongodb://agent-vm1:new-password@192.168.122.1:27017/agents\n")
            self.assertTrue(changed())

    def test_a_login_that_appears_later_is_noticed_too(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            changed = login_watch(home)
            self.assertFalse(changed())
            (home / ".config/agent-vm").mkdir(parents=True)
            (home / ".config/agent-vm/db.env").write_text("AGENT_DB_URI=mongodb://agent-vm1:pw@192.168.122.1/agents\n")
            self.assertTrue(changed())



class InventoryTests(unittest.TestCase):
    """What the heartbeat says about the VM's tools and jobs."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)

    def test_tools_come_from_both_agents_configs_and_the_agent_commands(self):
        (self.home / ".claude.json").write_text(json.dumps(
            {"mcpServers": {"chrome-devtools": {"command": "x", "env": {"SECRET": "never sent"}}, "agent-mail": {}}}))
        (self.home / ".codex").mkdir()
        (self.home / ".codex/config.toml").write_text('model = "m"\n[mcp_servers.chrome-devtools]\ncommand = "x"\n')
        (self.home / ".local/bin").mkdir(parents=True)
        for name in ("agent-db", "agent-chrome", "mongosh"):
            (self.home / ".local/bin" / name).write_text("#!/bin/sh\n")
        tools = inventory.installed_tools(self.home)
        self.assertEqual(tools, {"claude-code": ["agent-mail", "chrome-devtools"], "codex": ["chrome-devtools"],
                                 "commands": ["agent-chrome", "agent-db"]})
        self.assertNotIn("never sent", json.dumps(tools))

    def test_missing_or_broken_configs_leave_their_agent_out(self):
        (self.home / ".claude.json").write_text("{not json")
        self.assertEqual(inventory.installed_tools(self.home), {})

    def test_jobs_report_their_timer_and_last_run(self):
        jobs = self.home / ".config/agent-jobs"
        jobs.mkdir(parents=True)
        (jobs / "inbox-check.json").write_text("{}")
        (jobs / "enabled").write_text("inbox-check")
        calls = []

        class Result:
            def __init__(self, stdout):
                self.stdout = stdout

        def run(command, **_):
            calls.append(command)
            if command[4].endswith(".timer"):
                return Result("ActiveState=active\nNextElapseUSecRealtime=@1797336000\nLastTriggerUSec=@1797334200\n")
            return Result("ActiveState=inactive\nResult=exit-code\nExecMainStatus=1\n"
                          "ExecMainStartTimestamp=@1797334201\nExecMainExitTimestamp=@1797334290\n")

        found = inventory.scheduled_jobs(self.home, run)
        self.assertEqual(len(found), 1)
        job = found[0]
        self.assertEqual((job["name"], job["scheduled"], job["running"]), ("inbox-check", True, False))
        self.assertEqual((job["last_result"], job["exit_status"]), ("exit-code", 1))
        self.assertEqual(job["next_run"].timestamp(), 1797336000)
        self.assertEqual(job["last_run"].timestamp(), 1797334201)
        self.assertTrue(all(c[:4] == ["systemctl", "--user", "show", "--timestamp=unix"] for c in calls))

    def test_a_job_that_never_ran_has_no_times(self):
        (self.home / ".config/agent-jobs").mkdir(parents=True)
        (self.home / ".config/agent-jobs/inbox-check.json").write_text("{}")

        class Result:
            stdout = "ActiveState=inactive\nNextElapseUSecRealtime=\nExecMainStartTimestamp=@0\nResult=success\n"

        job = inventory.scheduled_jobs(self.home, lambda *a, **k: Result())[0]
        self.assertIsNone(job["last_run"])
        self.assertIsNone(job["next_run"])
        self.assertFalse(job["scheduled"])


if __name__ == "__main__":
    unittest.main()
