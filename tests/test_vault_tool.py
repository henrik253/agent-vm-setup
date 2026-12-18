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

    def test_the_handshake_lists_the_six_tools(self):
        answer = vault_tool.handle(self.vault, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})["result"]
        self.assertEqual(answer["serverInfo"]["name"], "agent-vault")
        tools = vault_tool.handle(self.vault, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools],
                         ["vault_search", "vault_read", "vault_write", "vault_log", "vault_archive", "vault_check"])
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
        self.assertIn("archived: 2026-12-18: the site closed", text)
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

    def test_a_vm_without_a_vault_is_told_how_to_get_one(self):
        missing = vault_tool.Vault(Path(self.temp.name) / "none", git=False)
        text, failed = vault_tool.call_tool(missing, "vault_search", {})
        self.assertTrue(failed)
        self.assertIn("enroll-vm-vault.sh", text)


class VaultCatalogTests(unittest.TestCase):
    def test_the_tidy_job_has_the_vault_tool_and_nothing_else(self):
        job = next(job for job in JOBS if job["name"] == "vault-tidy")
        self.assertEqual(job["tools"], ["agent-vault"])   # no shell, no browser, no database
        tool = next(tool for tool in TOOLS if tool["name"] == "agent-vault")
        self.assertEqual((tool["kind"], tool["scope"], tool["command"]), ("mcp", "agents", "agent-vault-mcp"))
        setup = (ROOT / "setup-agent-vm.sh").read_text()
        self.assertIn('python3 -I "$lib/agent_vault.py"', setup)


if __name__ == "__main__":
    unittest.main()
