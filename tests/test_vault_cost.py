"""tools/agent-vault/vault_cost.py: what vault look-ups cost, on made-up transcripts and a vault in a temporary folder."""

import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vault_cost", ROOT / "tools/agent-vault/vault_cost.py")
vault_cost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vault_cost)


class Transcript:
    """Writes a Claude Code transcript: answers with usage and tool calls, tool results, compactions."""

    def __init__(self, path: Path):
        self.path, self.lines, self.n = path, [], 0
        self.prompt = 10_000
        self.at = datetime.now(timezone.utc) - timedelta(hours=2)

    def _stamp(self):
        self.at += timedelta(seconds=30)
        return self.at.isoformat().replace("+00:00", "Z")

    def answer(self, tool=None, args=None, grew=0):
        """One answer. If tool is given it calls that tool; grew: by how many tokens the prompt grew since the last one."""
        self.n += 1
        self.prompt += grew
        content = [{"type": "tool_use", "id": f"t{self.n}", "name": tool, "input": args}] if tool else [{"type": "text", "text": "ok"}]
        self.lines.append({"type": "assistant", "timestamp": self._stamp(), "message": {
            "id": f"m{self.n}", "content": content,
            "usage": {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": self.prompt - 102, "output_tokens": 0}}})
        return f"t{self.n}"

    def result(self, use_id, text):
        self.lines.append({"type": "user", "timestamp": self._stamp(), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": use_id, "content": text}]}})

    def person(self, text):
        self.lines.append({"type": "user", "timestamp": self._stamp(), "message": {"role": "user", "content": text}})

    def compact(self):
        self.lines.append({"type": "system", "subtype": "compact_boundary", "timestamp": self._stamp()})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("".join(json.dumps(line) + "\n" for line in self.lines))


class VaultCostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.vault = self.tmp / "vault"
        for rel, size in (("projects/a.md", 900), ("projects/b.md", 900), ("sites/long.md", 20_000), ("notes/quiet.md", 300),
                          ("notes/secretword-plan.md", 300), ("index.md", 500)):
            (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / rel).write_text("x" * size)
        self.vaults = {"vault": self.vault}
        self.root = self.tmp / "projects"
        vault_cost.CLOSED = ("secretword",)
        self.addCleanup(setattr, vault_cost, "CLOSED", ())

    def run_scan(self):
        calls, ratio, measured = vault_cost.scan(7, self.root, self.vaults)
        return calls, vault_cost.summary(calls, ratio, measured, vault_cost.size(self.vaults), 7)

    def test_commands_are_sorted_by_what_they_do(self):
        c = vault_cost.classify_shell
        self.assertEqual(c('rg -il "job|linkedin" ~/vault 2>/dev/null | head')[0], "search")
        self.assertEqual(c("python3 -I ~/vault/tools/find.py how long | head -40")[0], "search")
        self.assertEqual(c("python3 -I ~/vault/tools/find.py --check")[0], "care")
        self.assertEqual(c("cat ~/vault/projects/a.md")[:4], ("read", "vault", ["projects/a.md"], True))
        self.assertEqual(c("sed -n 1,40p ~/vault/index.md")[0], "start")
        self.assertEqual(c("python3 -I ~/vault/tools/changes.py")[0], "start")
        self.assertEqual(c("cd ~/vault && git add -A && git commit -m x && git push")[0], "write")
        self.assertEqual(c("cp ~/vault/tools/find.py /tmp/x/")[0], "write")
        self.assertEqual(c("grep -n foo ~/shared-vault/README.md")[1], "shared-vault")
        self.assertIsNone(c("python3 -I ~/vault/tools/usage.py"), "a program that only lives in the vault is no look-up")
        self.assertIsNone(c("ls ~/workspace && git status"))
        self.assertEqual(vault_cost.classify("Read", {"file_path": "/home/u/vault/projects/a.md", "limit": 20})[3], False)
        self.assertEqual(vault_cost.classify("mcp__agent-vault__vault_search", {"query": "x"})[0], "search")

    def test_the_vault_tool_is_counted_over_mcp_and_in_the_shell(self):
        c, m = vault_cost.classify_shell, vault_cost.classify
        self.assertEqual(c('agent-vault find "how do I log in" | head -40')[:2], ("search", "vault"))
        self.assertEqual(c("~/.local/bin/agent-vault read shared:how-to/x.md"), ("read", "shared-vault", ["how-to/x.md"], True))
        self.assertEqual(c("agent-vault read projects/a.md 40 20"), ("read", "vault", ["projects/a.md"], False))
        self.assertEqual(c("agent-vault changes")[0], "start")
        self.assertEqual(c("agent-vault log 'did x'")[0], "write")
        self.assertEqual(c("""agent-vault call vault_read '{"path": "sites/long.md", "start": 5}'"""), ("read", "vault", ["sites/long.md"], False))
        self.assertIsNone(c("agent-vault said --days 2"))
        self.assertIsNone(c("agent-vault-cost --days 7"))
        self.assertIsNone(c("ls tools/agent-vault"))
        self.assertEqual(m("mcp__agent-vault__vault_read", {"path": "sites/long.md"}), ("read", "vault", ["sites/long.md"], True))
        self.assertEqual(m("mcp__agent-vault__vault_read", {"path": "shared:how-to/x.md", "start": 3, "lines": 9}),
                         ("read", "shared-vault", ["how-to/x.md"], False))
        self.assertEqual(m("mcp__agent-vault__vault_edit", {"path": "sites/long.md"})[0], "write")
        self.assertEqual(vault_cost.search_words("Bash", {"command": 'agent-vault find "log in at x" | head'}), "log in at x")

    def test_waste_is_found_and_named(self):
        (self.vault / "projects/b.md").write_text("The plan for the summer. " * 30)
        t = Transcript(self.root / "-w/one.jsonl")
        t.person("where is the plan?")
        s = t.answer("Bash", {"command": "python3 -I ~/vault/tools/find.py plan"})
        t.result(s, "projects/a.md:3  the plan\nprojects/quiet.md:1 nothing")
        r = t.answer("Read", {"file_path": "/home/u/vault/projects/b.md"}, grew=400)   # not shown by the search: it missed
        t.result(r, "b" * 900)
        again = t.answer("Read", {"file_path": "/home/u/vault/projects/b.md"}, grew=400)
        t.result(again, "b" * 900)
        n = t.answer("Bash", {"command": "python3 -I ~/vault/tools/find.py nothing here"}, grew=400)
        t.result(n, "Nothing found. Try other words, or read index.md.")
        whole = t.answer("Read", {"file_path": "/home/u/vault/sites/long.md"}, grew=40)
        t.result(whole, "y" * 20_000)
        t.answer(grew=8000)
        t.save()
        calls, r = self.run_scan()
        whys = {c["why"] for c in calls} - {""}
        self.assertEqual(whys, {"missed", "read again", "found nothing", "whole long note"})
        self.assertGreater(r["lookups"]["wasted"], 0)
        self.assertIn("TOO LONG: vault/sites/long.md", " ".join(r["too"]))
        self.assertEqual(r["misses"][0][0], "plan")

    def test_a_note_opened_by_habit_or_at_the_same_time_is_no_missed_search(self):
        (self.vault / "projects/b.md").write_text("How the boat is painted: two coats, then varnish.")
        find = "agent-vault find "
        def searches(*steps):
            """The searches of one chat, given as (command or note, text of the answer); a list is sent as one answer."""
            t = Transcript(self.root / "-w/miss.jsonl")
            t.person("go")
            for step in steps:
                batch = step if isinstance(step, list) else [step]
                ids = []
                for what, _ in batch:
                    ids.append(t.answer(*(("Bash", {"command": what}) if what.startswith(find) else ("Read", {"file_path": f"/home/u/vault/{what}"})), grew=300))
                for line in t.lines[-len(batch):]:                # one answer with several calls stands on several lines
                    line["message"]["id"] = f"m{ids[0]}"
                for use, (_, out) in zip(ids, batch):
                    t.result(use, out)
            t.answer(grew=300)
            t.save()
            return [(c["why"], c.get("wanted")) for c in self.run_scan()[0] if c["kind"] == "search"]

        other, boat = "projects/a.md:1  (A)\nsomething", "x" * 500
        self.assertEqual(searches((find + "paint the boat", other), ("projects/b.md", boat)), [("missed", "projects/b.md")])
        self.assertEqual(searches((find + "salary of a teacher", other), ("projects/b.md", boat)), [("", None)], "opened by habit")
        self.assertEqual(searches([(find + "paint the boat", other), ("projects/b.md", boat)]), [("", None)], "asked for together")
        self.assertEqual(searches((find + "paint the boat", "projects/a.md:1  (A)\nx"), ("projects/a.md", boat), ("projects/b.md", boat)),
                         [("", None)], "it found one note, the second was read for another reason")
        shown = "projects/b.md:1  (B)\nthe boat"
        self.assertEqual(searches((find + "lacquer for the boat", other), (find + "varnish for the boat", shown), ("projects/b.md", boat)),
                         [("missed", "projects/b.md"), ("", None)], "a second search with like words had to find it")
        self.assertEqual(searches((find + "teacher salary", other), (find + "varnish for the boat", shown), ("projects/b.md", boat)),
                         [("", None), ("", None)], "two questions, not one asked twice")

    def test_an_opened_note_gets_its_rank_and_a_compaction_ends_the_keeping(self):
        t = Transcript(self.root / "-w/two.jsonl")
        t.person("question")
        s = t.answer("Bash", {"command": "python3 -I ~/vault/tools/find.py plan"})
        t.result(s, "projects/b.md:1 first\nprojects/a.md:2 second")
        r = t.answer("Read", {"file_path": "/home/u/vault/projects/a.md", "limit": 30}, grew=300)
        t.result(r, "a" * 900)
        for _ in range(4):
            t.answer(grew=10)
        t.compact()
        for _ in range(9):
            t.answer(grew=10)
        t.save()
        calls, r = self.run_scan()
        read = next(c for c in calls if c["kind"] == "read")
        self.assertEqual(read["rank"], 2)
        self.assertEqual(read["kept_for"], 4, "only the answers before the compaction read it again")
        self.assertEqual(r["opened_rank"], {"2": 1})

    def test_the_tokens_are_measured_from_the_growth_of_the_prompt(self):
        t = Transcript(self.root / "-w/three.jsonl")
        for i in range(25):
            u = t.answer("Read", {"file_path": f"/home/u/vault/projects/a.md", "offset": i + 1}, grew=0 if i == 0 else 1000)
            t.result(u, "z" * 3000)
        t.answer(grew=1000)
        t.save()
        _, ratio, measured = vault_cost.scan(7, self.root, self.vaults)
        self.assertGreaterEqual(measured, 20)
        self.assertAlmostEqual(ratio, 3.0, places=2)

    def test_a_closed_topic_is_counted_and_never_named(self):
        t = Transcript(self.root / "-w/four.jsonl")
        t.person("x")
        s = t.answer("Bash", {"command": "python3 -I ~/vault/tools/find.py secretword budget"})
        t.result(s, "notes/secretword-plan.md:1 the budget")
        r = t.answer("Read", {"file_path": "/home/u/vault/notes/secretword-plan.md"}, grew=200)
        t.result(r, "s" * 300)
        t.answer(grew=200)
        t.save()
        calls, r = self.run_scan()
        self.assertEqual(r["closed_calls"], 2)
        text = vault_cost.report(r, misses=True) + json.dumps(r)
        self.assertNotIn("secretword", text)

    def test_a_filter_that_leaves_the_closed_topic_out_is_no_look_into_it(self):
        for command, closed in (("cat ~/vault/projects/a.md | grep -vi secretword", False), ("rg plan ~/vault --glob '!*secretword*'", False),
                                ("git -C ~/vault diff -- . ':!*secretword*'", False), ("find ~/vault -not -name '*secretword*'", False),
                                ("grep -i secretword ~/vault/projects/a.md", True), ("cat ~/vault/notes/secretword-plan.md | grep -v secretword", True),
                                ("rg 'plan|secretword' ~/vault", True)):
            self.assertEqual(vault_cost.is_closed(vault_cost.without_filters(command)), closed, command)
        t = Transcript(self.root / "-w/filter.jsonl")
        r = t.answer("Bash", {"command": "cat ~/vault/projects/a.md | grep -vi secretword"})
        t.result(r, "a" * 900)
        t.answer(grew=400)
        t.save()
        calls, _ = self.run_scan()
        self.assertEqual((calls[0]["closed"], calls[0]["notes"]), (False, ["projects/a.md"]))

    def test_a_forked_agent_does_not_count_its_parents_results_twice(self):
        for name in ("-w/parent.jsonl", "-w/parent/subagents/agent-fork.jsonl"):
            t = Transcript(self.root / name)
            r = t.answer("Read", {"file_path": "/home/u/vault/projects/a.md"})
            t.result(r, "a" * 900)
            t.answer(grew=400)
            t.save()
        calls, _ = self.run_scan()
        self.assertEqual(len(calls), 1)

    def test_the_care_jobs_own_reads_are_upkeep_and_not_counted(self):
        for name in ("-home-u-agent-jobs-vault-care/run.jsonl", "-w/chat.jsonl"):
            t = Transcript(self.root / name)
            r = t.answer("Read", {"file_path": "/home/u/vault/sites/long.md"})
            t.result(r, "x" * 20_000)
            t.answer(grew=8000)
            t.save()
        calls, _ = self.run_scan()
        self.assertEqual(len(calls), 1)

    def test_a_long_note_kept_as_it_is_is_named_apart_from_the_work(self):
        (self.vault / ".keep-as-is").write_text("# the person's own\nsites/long.md\n")
        _, r = self.run_scan()
        self.assertFalse(any("sites/long.md" in x for x in r["too"]))
        self.assertEqual(len(r["kept_long"]), 1)
        self.assertIn("vault/sites/long.md", r["kept_long"][0])

    def test_old_days_are_kept_when_their_transcripts_are_gone(self):
        state = self.tmp / "state/days.json"
        state.parent.mkdir()
        state.write_text(json.dumps({"2020-01-01": {"units": 1.5, "waste": 0.5, "size": {"notes": 3, "kb": 9}}}))
        r = {"per_day": {"2020-01-02": {"units": 2.0, "waste": 0.0}}, "sizes": {"vault": {"notes": 4, "kb": 10}}}
        kept = vault_cost.keep_days(r, state, "2020-01-02")
        self.assertEqual(kept["2020-01-01"]["units"], 1.5)
        self.assertEqual(kept["2020-01-02"], {"units": 2.0, "waste": 0.0, "size": {"notes": 4, "kb": 10}})
        self.assertEqual(json.loads(state.read_text()), kept)

    def test_notes_nobody_looked_at_are_listed(self):
        t = Transcript(self.root / "-w/five.jsonl")
        r = t.answer("Read", {"file_path": "/home/u/vault/projects/a.md"})
        t.result(r, "a" * 900)
        t.answer(grew=400)
        t.save()
        _, r = self.run_scan()
        self.assertIn("notes/quiet.md", r["not_looked_at"])
        self.assertNotIn("projects/a.md", r["not_looked_at"])
        self.assertFalse(any("secretword" in n for n in r["not_looked_at"]))


if __name__ == "__main__":
    unittest.main()
