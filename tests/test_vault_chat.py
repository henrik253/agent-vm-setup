"""tools/agent-vault/vault_changes.py and vault_said.py: what the person changed in the notes, and what was said in the chats."""

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"tools/agent-vault/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


changes, said = load("vault_changes"), load("vault_said")


def output(function, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = function(list(args))
    return code, out.getvalue()


class ChangesTests(unittest.TestCase):
    def git(self, root, *args, mail="vm+agent@example.com"):
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=x", "-c", f"user.email={mail}", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.remote, self.vault, self.phone = base / "remote.git", base / "vault", base / "phone"
        self.git(base, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.git(base, "init", "-q", "-b", "main", str(self.vault))
        (self.vault / ".closed-topics").write_text("# closed by the person\nsecretword\n")
        (self.vault / "a.md").write_text("one\n")
        self.git(self.vault, "add", "-A")
        self.git(self.vault, "commit", "-qm", "start")
        self.git(self.vault, "remote", "add", "origin", str(self.remote))
        self.git(self.vault, "push", "-qu", "origin", "main")
        self.git(base, "clone", "-q", str(self.remote), str(self.phone))
        for name, value in (("OWN", self.vault), ("SHARED", base / "none")):
            patch = unittest.mock.patch.object(changes, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_persons_commits_are_shown_once_and_those_of_agents_never(self):
        self.assertEqual(output(changes.main)[0], 3)                                     # remembers the place
        (self.phone / "a.md").write_text("one\nplease do it differently\nabout secretword\n")
        (self.phone / "secretword.md").write_text("hidden\n")
        self.git(self.phone, "add", "-A")
        self.git(self.phone, "commit", "-qm", "his comment", mail="person@example.com")
        self.git(self.phone, "commit", "-q", "--allow-empty", "-m", "an agent elsewhere")
        self.git(self.phone, "push", "-q")
        self.assertEqual(output(changes.main, "--wait", "5")[0], 0)                      # the watcher ends, and remembers nothing
        code, text = output(changes.main)
        self.assertEqual(code, 0)
        self.assertIn("his comment", text)
        self.assertIn("+please do it differently", text)
        self.assertIn("1 file(s) on a closed topic", text)
        self.assertNotIn("secretword", text)
        self.assertNotIn("an agent elsewhere", text)
        self.assertIn("please do it differently", (self.vault / "a.md").read_text())     # the folder is up to date
        self.assertEqual(output(changes.main)[0], 3)
        self.assertEqual(output(changes.main, "--days", "2")[0], 0)
        self.assertEqual(output(changes.main, "--days")[0], 1)

    def test_commits_github_does_not_have_are_named(self):
        output(changes.main)
        (self.vault / "a.md").write_text("two\n")
        self.git(self.vault, "commit", "-qam", "mine")
        (self.phone / "b.md").write_text("b\n")
        self.git(self.phone, "add", "-A")
        self.git(self.phone, "commit", "-qm", "his", mail="person@example.com")
        self.git(self.phone, "push", "-q")
        self.assertIn("pull --rebase", output(changes.main)[1])


class SaidTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        (self.base / ".closed-topics").write_text("secretword\n")
        now = datetime.now(timezone.utc)
        ago = lambda hours: (now - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
        rows = [{"type": "user", "timestamp": ago(60), "message": {"content": "an old wish about the kettle"}},
                {"type": "user", "timestamp": ago(5), "message": {"content": "please fix the lamp\nand the secretword"}},
                {"type": "user", "timestamp": ago(4), "message": {"content": [{"type": "tool_result", "content": "noise"}]}},
                {"type": "user", "timestamp": ago(4), "message": {"content": "<system-reminder>noise</system-reminder>"}},
                {"type": "assistant", "timestamp": ago(3), "message": {"content": [{"type": "text", "text": "The lamp is fixed. I will test it tomorrow."}]}},
                {"type": "attachment", "timestamp": ago(2), "attachment": {"type": "queued_command", "prompt": "and the door"}},
                {"type": "assistant", "timestamp": ago(1), "isSidechain": True, "message": {"content": "a helper"}}]
        (self.base / "chat.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        for name, value in (("SESSIONS", self.base), ("VAULT", self.base), ("KEPT", self.base / "state/said")):
            patch = unittest.mock.patch.object(said, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_only_words_of_the_time_asked_for_without_closed_lines(self):
        code, text = output(said.main)
        self.assertEqual(code, 0)
        for wanted in ("please fix the lamp", "The lamp is fixed", "and the door"):
            self.assertIn(wanted, text)
        for unwanted in ("kettle", "secretword", "noise", "a helper"):
            self.assertNotIn(unwanted, text)
        self.assertNotIn("The lamp is fixed", output(said.main, "--only", "person")[1])

    def test_promises_and_words_are_found(self):
        text = output(said.main, "--promises", "--only", "agent")[1]
        self.assertIn("I will test it tomorrow.", text)
        self.assertNotIn("The lamp is fixed", text)
        self.assertIn("kettle", output(said.main, "--days", "9", "--all-chats", "--find", "Kettle", "wish")[1])
        self.assertEqual(output(said.main, "--find", "kettle")[0], 3)

    def test_the_record_keeps_the_words_when_the_session_file_is_gone(self):
        chat = self.base / "chat.jsonl"
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        said_now = ["the password for the shed:\n\nhunter2\nplease paint it", "take ghp_" + "a" * 36 + "\nand the roof", "x" * 9000]
        with chat.open("a") as file:
            file.writelines(json.dumps({"type": "user", "timestamp": now, "message": {"content": text}}) + "\n" for text in said_now)
        before = output(said.main, "--days", "9", "--all-chats")[1]
        self.assertIn("7 new messages", output(said.main, "--keep")[1])
        self.assertIn("0 new messages", output(said.main, "--keep")[1])
        self.assertEqual(before, output(said.main, "--days", "9", "--all-chats")[1])            # nothing is shown twice
        chat.unlink()
        self.assertIn("kettle", output(said.main, "--days", "9", "--all-chats", "--find", "kettle")[1])
        self.assertEqual(output(said.main, "--days", "1", "--all-chats", "--find", "kettle")[0], 3)
        files = [file for file in (self.base / "state/said").iterdir()]
        kept = "".join(file.read_text() for file in files)
        for wanted in ("please paint it", "and the roof", "x" * 4000):
            self.assertIn(wanted, kept)
        for unwanted in ("hunter2", "ghp_", "secretword", "x" * 4001):
            self.assertNotIn(unwanted, kept)
        self.assertEqual({file.stat().st_mode & 0o077 for file in files if file.suffix == ".jsonl"}, {0})


if __name__ == "__main__":
    unittest.main()
