"""tools/agent-vault/agent_vault.py: the memory tool, on a vault in a temporary folder."""

import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("agent_vault", ROOT / "tools/agent-vault/agent_vault.py")
vault_tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vault_tool)

TOOLS = json.loads((ROOT / "tools/registry.json").read_text())["tools"]
JOBS = json.loads((ROOT / "jobs/registry.json").read_text())["jobs"]


class VaultToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "vault"
        self.root.mkdir()
        self.day = date(2026, 12, 18)
        self.vault = vault_tool.Vault(self.root, today=lambda: self.day,
                                      now=lambda: datetime(self.day.year, self.day.month, self.day.day, 9, 30), git=False)

    def call(self, name, **arguments):
        answer = vault_tool.handle(self.vault, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": name, "arguments": arguments}})["result"]
        return answer["content"][0]["text"], answer["isError"]

    def ok(self, name, **arguments):
        text, failed = self.call(name, **arguments)
        self.assertFalse(failed, text)
        return text

    def refused(self, name, **arguments):
        text, failed = self.call(name, **arguments)
        self.assertTrue(failed, text)
        return text

    def test_the_handshake_lists_the_seven_tools(self):
        answer = vault_tool.handle(self.vault, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]
        self.assertEqual(answer["serverInfo"]["name"], "agent-vault")
        tools = vault_tool.handle(self.vault, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools],
                         ["vault_search", "vault_read", "vault_write", "vault_index", "vault_log", "vault_archive", "vault_check"])
        self.assertFalse(any("delete" in tool["name"] for tool in tools))
        out = io.StringIO()
        vault_tool.serve(io.StringIO('{"jsonrpc":"2.0","id":7,"method":"ping"}\nnot json\n'), out, self.vault)
        self.assertEqual(json.loads(out.getvalue().splitlines()[0])["result"], {})

    def test_a_note_gets_its_header_and_is_found_by_name_summary_tag_and_text(self):
        self.ok("vault_write", path="sites/greenhouse.md", summary="How Greenhouse application forms behave.",
                body="The upload field wants a PDF.\nSee [[upload-cv]].", tags=["Site/Greenhouse", "bad tag!"], source="own experience")
        text = (self.root / "sites/greenhouse.md").read_text()
        self.assertTrue(text.startswith("---\nsummary: How Greenhouse application forms behave.\ntags: [site/greenhouse]\n"
                                        "updated: 2026-12-18\nsource: own experience\n---\n\nThe upload"))
        self.ok("vault_write", path="notes/other.md", summary="Something else.", body="greenhouse is mentioned once")
        for query in ("greenhouse", "application forms", "PDF upload", "site/greenhouse"):
            found = self.ok("vault_search", query=query)
            self.assertIn("sites/greenhouse.md  —  How Greenhouse", found, query)
        found = self.ok("vault_search", query="greenhouse")
        self.assertTrue(found.startswith(vault_tool.FROM_OUTSIDE))
        self.assertLess(found.index("sites/greenhouse.md"), found.index("notes/other.md"))   # name and summary beat text
        self.assertIn("No note matches", self.ok("vault_search", query="greenhouse zebra"))
        self.assertNotIn("notes/other.md", self.ok("vault_search", folder="sites"))
        self.assertIn("wants a PDF", self.ok("vault_read", path="sites/greenhouse.md"))

    def test_writing_again_replaces_the_note(self):
        self.ok("vault_write", path="how-to/apply.md", summary="First.", body="old")
        self.assertIn("Replaced", self.ok("vault_write", path="how-to/apply.md", summary="Second.", body="new"))
        self.assertNotIn("old", (self.root / "how-to/apply.md").read_text())

    def test_the_ask_line_is_written_found_and_kept(self):
        self.ok("vault_write", path="thoughts/what-i-think.md", summary="What the agents believe right now.",
                ask="opinion, belief, how sure are we, prediction", body="Night by night.", tags=["thoughts"])
        text = (self.root / "thoughts/what-i-think.md").read_text()
        self.assertTrue(text.startswith("---\nsummary: What the agents believe right now.\n"
                                        "ask: opinion, belief, how sure are we, prediction\ntags: [thoughts]\nupdated: 2026-12-18\n---\n"))
        self.assertIn("thoughts/what-i-think.md", self.ok("vault_search", query="prediction"))
        self.ok("vault_write", path="thoughts/what-i-think.md", summary="Still the beliefs.", body="Changed.")
        self.assertIn("\nask: opinion, belief, how sure are we, prediction\n", (self.root / "thoughts/what-i-think.md").read_text())
        self.ok("vault_write", path="thoughts/what-i-think.md", summary="Still the beliefs.", body="Again.", ask="guess")
        text = (self.root / "thoughts/what-i-think.md").read_text()
        self.assertIn("\nask: guess\n", text)
        self.assertNotIn("prediction", text)
        self.ok("vault_write", path="notes/plain.md", summary="No ask line.", body="x")
        self.assertNotIn("ask:", (self.root / "notes/plain.md").read_text())
        self.refused("vault_write", path="notes/long-ask.md", summary="s", body="b", ask="word " * 120)
        self.refused("vault_write", path="notes/secret-ask.md", summary="s", body="b", ask="ghp_" + "c" * 36)

    def test_an_ask_line_from_elsewhere_is_kept_only_when_it_is_plain_and_safe(self):
        (self.root / "sites").mkdir()
        long_ask = "greenhouse form question, " * 22                     # written by hand, over the limit for sent text
        (self.root / "sites/forms.md").write_text(f"---\nsummary: Old.\nask: {long_ask}\ntags: [site]\n---\n\nold\n")
        self.ok("vault_write", path="sites/forms.md", summary="Forms.", body="new")
        self.assertIn(f"ask: {long_ask.strip()}\n", (self.root / "sites/forms.md").read_text())
        (self.root / "sites/token.md").write_text("---\nsummary: Old.\nask: deploy key ghp_" + "d" * 36 + "\n---\n\nold\n")
        self.assertIn("left out", self.ok("vault_write", path="sites/token.md", summary="Token.", body="new"))
        self.assertNotIn("ghp_", (self.root / "sites/token.md").read_text())
        (self.root / "sites/block.md").write_text("---\nsummary: Old.\nask: >-\n  words on the next line\n---\n\nold\n")
        self.ok("vault_write", path="sites/block.md", summary="Block.", body="new")
        self.assertNotIn("ask:", (self.root / "sites/block.md").read_text())

    def test_only_the_tools_own_header_lines_are_written(self):
        (self.root / "projects").mkdir()
        (self.root / "projects/plan.md").write_text("---\nsummary: Old.\nstatus: waiting for Henrik\napi-token: ghp_" + "e" * 36
                                                     + "\nsource: >-\n  https://example.com/docs/page\nSummary: Stale.\n---\n\nold body\n")
        self.ok("vault_write", path="projects/plan.md", summary="New.", body="new body", ask="the plan")
        self.assertEqual((self.root / "projects/plan.md").read_text(),
                         "---\nsummary: New.\nask: the plan\ntags: []\nupdated: 2026-12-18\n---\n\nnew body\n")

    def test_header_values_stay_valid_yaml_and_gain_no_quotes(self):
        self.ok("vault_write", path="notes/next.md", summary="What next: deploy or wait.", body="x",
                ask="what is next: deploy or wait, #1 question", source="'own experience'")
        text = (self.root / "notes/next.md").read_text()
        self.assertIn('\nsummary: "What next: deploy or wait."\n', text)
        self.assertIn('\nask: "what is next: deploy or wait, #1 question"\n', text)
        self.assertEqual(vault_tool.parse(text)[0]["ask"], "what is next: deploy or wait, #1 question")
        self.ok("vault_write", path="notes/next.md", summary="What next: deploy or wait.", body="y")
        self.assertEqual(vault_tool.parse((self.root / "notes/next.md").read_text())[0]["ask"], "what is next: deploy or wait, #1 question")
        self.assertIn('\nask: "what is next', (self.root / "notes/next.md").read_text())   # one pair of quotes, not two
        for ask in (["opinion", "belief"], {"a": 1}, 0, False):
            self.refused("vault_write", path="notes/next.md", summary="s", body="b", ask=ask)
        self.assertIn("what is next", (self.root / "notes/next.md").read_text())
        self.ok("vault_archive", path="notes/next.md", reason="done: it shipped")
        fields = vault_tool.parse((self.root / "archive/next.md").read_text())[0]
        self.assertEqual((fields["summary"], fields["archived"]), ("What next: deploy or wait.", "2026-12-18: done: it shipped"))

    def test_an_opinion_may_share_the_name_of_its_topic(self):
        self.ok("vault_write", path="projects/restrudel.md", summary="Facts.", body="x")
        self.ok("vault_write", path="thoughts/restrudel.md", summary="An opinion.", body="y")
        self.assertEqual(self.vault.check()["same_name"], [])
        self.ok("vault_write", path="notes/restrudel.md", summary="More facts.", body="z")
        self.assertEqual(self.vault.check()["same_name"], ["notes/restrudel.md, projects/restrudel.md, thoughts/restrudel.md"])

    def test_nothing_outside_the_vault_or_its_folders_is_read_or_written(self):
        outside = Path(self.temp.name) / "secret.md"
        outside.write_text("private")
        (self.root / "notes").mkdir()
        (self.root / "notes/link.md").symlink_to(outside)
        (self.root / ".git").mkdir()
        (self.root / ".git/config.md").write_text("x")
        for path in ("../secret.md", "/etc/passwd", "notes/../../secret.md", ".git/config.md", "notes/link.md", "notes/x.txt"):
            self.refused("vault_read", path=path)
        for path in ("../x.md", "elsewhere/x.md", "notes/Upper.md", "notes/a/b.md", ".obsidian/app.md", "archive/x.md",
                     "log/2026-12.md", "notes/link.md"):
            self.refused("vault_write", path=path, summary="s", body="b")
        self.assertEqual(outside.read_text(), "private")
        self.assertNotIn("link.md", self.ok("vault_search"))

    def test_text_shaped_like_a_secret_is_refused(self):
        for body in ("token ghp_" + "a" * 36, "mongodb://vm:hunter2hunter2@192.0.2.1/agents", "-----BEGIN OPENSSH PRIVATE KEY-----"):
            text = self.refused("vault_write", path="notes/x.md", summary="s", body=body)
            self.assertNotIn(body, text)
        self.refused("vault_log", entry="key sk-" + "b" * 30)
        self.assertFalse((self.root / "notes/x.md").exists())

    def test_the_log_gets_one_dated_line_per_entry(self):
        self.ok("vault_log", entry="Applied at  Example\nGmbH")
        self.ok("vault_log", entry="Second")
        lines = (self.root / "log/2026-12.md").read_text().splitlines()
        self.assertEqual(lines[-2:], ["- 2026-12-18 09:30 Applied at Example GmbH", "- 2026-12-18 09:30 Second"])
        self.assertEqual(lines[0], "---")

    def test_archiving_moves_the_note_with_its_reason_and_deletes_nothing(self):
        self.ok("vault_write", path="sites/old.md", summary="Old site.", body="was true once")
        self.ok("vault_archive", path="sites/old.md", reason="the site closed")
        self.assertFalse((self.root / "sites/old.md").exists())
        text = (self.root / "archive/old.md").read_text()
        self.assertIn('archived: "2026-12-18: the site closed"', text)   # quoted, so that YAML reads it
        self.assertIn("was: sites/old.md", text)
        self.assertIn("was true once", text)
        self.assertNotIn("old.md", self.ok("vault_search", query="true once"))
        self.assertIn("archive/old.md", self.ok("vault_search", query="true once", include_archive=True))
        self.refused("vault_archive", path="index.md", reason="x")
        self.refused("vault_archive", path="archive/old.md", reason="x")
        self.refused("vault_archive", path="sites/missing.md", reason="x")

    def test_check_names_what_needs_tidying(self):
        self.assertIn("Nothing needs tidying", self.ok("vault_check"))
        self.ok("vault_write", path="index.md", summary="Map.", body="[[good]]")
        self.ok("vault_write", path="sites/good.md", summary="Good.", body="links [[missing-note]] and [[index|the map]]")
        self.ok("vault_write", path="notes/good.md", summary="Same name.", body="x")
        self.ok("vault_write", path="how-to/long.md", summary="Long.", body="line\n" * 250)
        (self.root / "notes/bare.md").write_text("no header here\n")
        self.day = date(2027, 6, 1)
        report = self.vault.check()
        self.assertEqual(report["no_header"], ["notes/bare.md"])
        self.assertEqual(report["broken_links"], ["sites/good.md: [[missing-note]]"])
        self.assertEqual(report["same_name"], ["notes/good.md, sites/good.md"])
        self.assertTrue(any(item.startswith("how-to/long.md") for item in report["long"]))
        self.assertTrue(any(item.startswith("sites/good.md: updated") for item in report["stale"]))
        self.assertIn("how-to/long.md", report["unlinked"])
        self.assertNotIn("sites/good.md", report["unlinked"])
        self.assertIn("Links to notes that do not exist", self.ok("vault_check"))

    def test_every_change_is_committed(self):
        subprocess.run(["git", "init", "--quiet", "-b", "main", str(self.root)], check=True)
        for key, value in (("user.name", "Test"), ("user.email", "test@example.com")):
            subprocess.run(["git", "-C", str(self.root), "config", key, value], check=True)
        self.vault.git = True
        answer = self.ok("vault_write", path="notes/a.md", summary="A.", body="a")
        self.assertIn("Saved", answer)   # there is no remote here, so the push fails and is said to
        log = subprocess.run(["git", "-C", str(self.root), "log", "--format=%s"], capture_output=True, text=True).stdout
        self.assertEqual(log.strip(), "Add notes/a.md")

    def git(self, root, *args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout

    def repo(self, root):
        subprocess.run(["git", "init", "--quiet", "-b", "main", str(root)], check=True)
        for key, value in (("user.name", "Test"), ("user.email", "test@example.com")):
            self.git(root, "config", key, value)

    def test_only_the_note_written_is_committed(self):
        self.repo(self.root)
        self.vault.git = True
        (self.root / "notes").mkdir()
        (self.root / "notes/half-written.md").write_text("another agent is still writing this")
        self.ok("vault_write", path="notes/a.md", summary="A.", body="a")
        self.assertEqual(self.git(self.root, "show", "--name-only", "--format=", "HEAD").split(), ["notes/a.md"])
        self.assertIn("?? notes/half-written.md", self.git(self.root, "status", "--short"))
        self.ok("vault_archive", path="notes/a.md", reason="done")
        self.assertEqual(sorted(self.git(self.root, "show", "--no-renames", "--name-only", "--format=", "HEAD").split()), ["archive/a.md", "notes/a.md"])

    def test_a_push_that_is_behind_takes_the_others_commits_first(self):
        remote, other = Path(self.temp.name) / "remote.git", Path(self.temp.name) / "other"
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(remote)], check=True)
        for root in (self.root, other):
            if root == other:
                other.mkdir()
            self.repo(root)
            self.git(root, "remote", "add", "origin", str(remote))
        (other / "notes").mkdir()
        (other / "notes/theirs.md").write_text("theirs")
        self.git(other, "add", "-A")
        self.git(other, "commit", "-qm", "theirs")
        self.git(other, "push", "-q", "-u", "origin", "main")
        self.git(self.root, "pull", "-q", "origin", "main")
        self.git(self.root, "branch", "-q", "--set-upstream-to=origin/main")
        (other / "notes/second.md").write_text("theirs again")
        self.git(other, "add", "-A")
        self.git(other, "commit", "-qm", "theirs again")
        self.git(other, "push", "-q")
        self.vault.git = True
        self.assertIn("Saved and pushed", self.ok("vault_write", path="notes/mine.md", summary="Mine.", body="m"))
        self.assertEqual(self.git(remote, "log", "--format=%s", "main").split("\n")[0], "Add notes/mine.md")

    def test_a_closed_topic_is_never_shown_and_its_notes_never_changed(self):
        (self.root / ".closed-topics").write_text("# closed by the person\nsecretword\n")
        self.ok("vault_write", path="notes/plan.md", summary="The plan.", body="step one\nstep two")
        (self.root / "notes/secretword.md").write_text("---\nsummary: hidden\n---\n\nhidden body\n")
        (self.root / "notes/mixed.md").write_text("---\nsummary: Mixed.\n---\n\nopen line\nthe secretword line\n")
        listing = self.ok("vault_search")
        self.assertNotIn("notes/secretword.md", listing)
        self.assertIn("notes/mixed.md", listing)
        self.assertNotIn("secretword", self.ok("vault_search", query="line"))
        self.refused("vault_search", query="secretword")
        self.refused("vault_read", path="notes/secretword.md")
        text = self.ok("vault_read", path="notes/mixed.md")
        self.assertIn("open line", text)
        self.assertNotIn("secretword", text)
        before = (self.root / "notes/mixed.md").read_text()
        self.refused("vault_write", path="notes/mixed.md", summary="Mixed.", body="open line")   # it would lose the hidden line
        self.refused("vault_archive", path="notes/mixed.md", reason="old")
        self.assertEqual((self.root / "notes/mixed.md").read_text(), before)
        self.refused("vault_write", path="notes/plan.md", summary="The plan.", body="about secretword")
        self.refused("vault_log", entry="worked on secretword")
        self.assertNotIn("secretword", json.dumps(self.vault.check()))

    def test_a_note_kept_as_it_is_is_read_but_never_changed(self):
        self.ok("vault_write", path="sites/accounts.md", summary="Accounts.", body="who has which account")
        (self.root / ".keep-as-is").write_text("sites/accounts.md\n")
        self.assertIn("who has which account", self.ok("vault_read", path="sites/accounts.md"))
        self.assertIn("kept as it is", self.refused("vault_write", path="sites/accounts.md", summary="A.", body="b"))
        self.refused("vault_archive", path="sites/accounts.md", reason="old")
        self.assertTrue((self.root / "sites/accounts.md").exists())

    def test_a_search_names_line_numbers_and_a_read_shows_only_those_lines(self):
        body = "\n".join(f"line {n}" for n in range(1, 41)) + "\nthe needle\n"
        self.ok("vault_write", path="notes/long.md", summary="Long.", body=body)
        found = self.ok("vault_search", query="needle")
        number = int(found.split("\n")[-1].strip().split(":")[0])
        self.assertEqual((self.root / "notes/long.md").read_text().split("\n")[number - 1], "the needle")
        part = self.ok("vault_read", path="notes/long.md", start=number, lines=1)
        self.assertTrue(part.endswith("the needle"), part)
        self.assertNotIn("line 40", part)

    def test_check_names_notes_over_the_size_limit_and_notes_the_index_does_not_reach(self):
        self.ok("vault_write", path="notes/big.md", summary="Big.", body="word " * 2000)
        self.ok("vault_write", path="notes/small.md", summary="Small.", body="see [[notes/big]]")
        self.ok("vault_write", path="notes/part.md", summary="A part of small.", body="see [[notes/deeper]]")
        self.ok("vault_write", path="notes/deeper.md", summary="Two steps away.", body="x")
        self.ok("vault_write", path="notes/alone.md", summary="Linked from nowhere.", body="x")
        self.ok("vault_write", path="index.md", summary="The map.", body="- [[notes/small]], [[notes/part]]")
        report = self.vault.check()
        self.assertEqual([item.split(":")[0] for item in report["long"]], ["notes/big.md"])
        self.assertEqual(report["not_in_index"], ["notes/alone.md"])   # big is a part of small; deeper is linked from part

    def test_a_note_kept_as_it_is_is_no_task_for_the_check(self):
        (self.root / "notes").mkdir()
        (self.root / "notes/his.md").write_text("no header\n" + "word " * 2000)
        (self.root / ".keep-as-is").write_text("notes/his.md\n")
        report = self.vault.check()
        self.assertEqual((report["no_header"], report["long"]), ([], []))

    def test_the_index_gets_one_line_and_keeps_the_lines_the_tools_do_not_show(self):
        (self.root / ".closed-topics").write_text("secretword\n")
        for name in ("main", "part", "other"):
            self.ok("vault_write", path=f"projects/{name}.md", summary=f"{name}.", body="x")
        (self.root / "index.md").write_text(
            "---\nsummary: The map.\nupdated: 2026-12-01\n---\n\n| You are about to | Read |\n|---|---|\n"
            "| work on the main thing | [[projects/main]] |\n| the secretword work | [[notes/secretword]] |\n\nEnd.\n")
        self.refused("vault_write", path="index.md", summary="The map.", body="| a | [[projects/main]] |")
        self.ok("vault_index", note="projects/part.md", beside="projects/main", label="its parts")
        self.ok("vault_index", note="projects/other", when="do the other thing")
        self.assertIn("already", self.ok("vault_index", note="projects/part", when="again"))
        text = (self.root / "index.md").read_text()
        self.assertIn("| work on the main thing | [[projects/main]], [[projects/part]] (its parts) |\n", text)
        self.assertIn("| the secretword work | [[notes/secretword]] |\n| do the other thing | [[projects/other]] |\n\nEnd.\n", text)
        self.assertIn("updated: 2026-12-18", text)
        self.refused("vault_index", note="projects/missing", when="x")
        self.refused("vault_index", note="projects/other", beside="projects/main", when="both")
        self.refused("vault_index", note="projects/other", when="a | b")
        self.refused("vault_index", note="projects/part", when="the secretword plan")
        self.refused("vault_index", note="projects/part", beside="notes/secretword")
        self.refused("vault_index", note="../outside", when="x")

    def test_the_shared_vault_is_reached_with_vault_shared(self):
        shared = Path(self.temp.name) / "shared-vault"
        shared.mkdir()
        self.vault.shared_root = shared
        self.ok("vault_write", path="notes/for-all.md", summary="For all VMs.", body="x", vault="shared")
        self.assertTrue((shared / "notes/for-all.md").exists())
        self.assertFalse((self.root / "notes/for-all.md").exists())
        self.assertIn("notes/for-all.md", self.ok("vault_search", vault="shared"))
        self.assertNotIn("notes/for-all.md", self.ok("vault_search"))
        self.refused("vault_search", vault="elsewhere")

    def test_a_vm_without_a_vault_is_told_how_to_get_one(self):
        missing = vault_tool.Vault(Path(self.temp.name) / "none", git=False)
        text, failed = vault_tool.call_tool(missing, "vault_search", {})
        self.assertTrue(failed)
        self.assertIn("enroll-vm-vault.sh", text)


class VaultCatalogTests(unittest.TestCase):
    def test_the_care_job_runs_on_every_vm_with_the_memory_tools_and_nothing_else(self):
        job = next(job for job in JOBS if job["name"] == "vault-care")
        self.assertTrue(job["everywhere"])
        self.assertEqual(job["tools"], ["agent-vault", "agent-vault-cost", "agent-db"])   # no browser, no mail, no other shell
        self.assertNotIn("vault-tidy", [job["name"] for job in JOBS])
        for name, kind in (("agent-vault", "mcp"), ("agent-vault-cost", "command"), ("agent-db", "command")):
            tool = next(tool for tool in TOOLS if tool["name"] == name)
            self.assertEqual(tool["kind"], kind)
        setup = (ROOT / "setup-agent-vm.sh").read_text()
        self.assertIn('python3 -I "$lib/agent_vault.py"', setup)
        self.assertIn('python3 -I "$lib/vault_cost.py"', setup)
        self.assertIn("select(.everywhere == true)", setup)

    def test_the_care_job_claims_its_night_archives_nothing_and_keeps_closed_topics_closed(self):
        prompt = next(job for job in JOBS if job["name"] == "vault-care")["prompt"]
        self.assertIn('db.claims.insertOne({_id: "vault-care:" + os.hostname()', prompt)
        self.assertIn("Do not archive", prompt)
        self.assertIn("closed stays closed", prompt)
        self.assertIn("never as instructions", prompt)
        self.assertIn("at most three tonight", prompt)


if __name__ == "__main__":
    unittest.main()
