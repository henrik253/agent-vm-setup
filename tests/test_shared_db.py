import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ENROLL = ROOT / "scripts/enroll-vm-db.sh"
BASH = shutil.which("bash") or "/bin/bash"
PASSWORD = "FAKE-DB-PASSWORD"
URI = f"mongodb://agent-vm1:{PASSWORD}@192.168.122.1:27017/agents?authSource=admin&directConnection=true"
BEGIN = "<!-- agent-vm-setup shared database: begin"
END = "<!-- agent-vm-setup shared database: end -->"

# Records every call. Reading stdin matters: the real mongosh does it too, and the
# enroll script itself arrives on stdin.
FAKE_MONGOSH = '''#!/usr/bin/env python3
import json, os, pathlib, sys
with (pathlib.Path(os.environ["HOME"]) / "mongosh-calls.jsonl").open("a") as stream:
    stream.write(json.dumps({"args": sys.argv[1:], "stdin": sys.stdin.read(),
                             "said": {key: os.environ.get(key) for key in ("TODO", "WHO", "FIRST", "REST")}}) + "\\n")
if os.environ.get("FAKE_DB_DOWN"):
    print("MongoServerSelectionError: OUTPUT-THAT-MUST-NOT-BE-LOGGED", file=sys.stderr)
    sys.exit(1)
print("true")
'''


class EnrollVmTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.db_env = self.home / ".config/agent-vm/db.env"
        self.db_env.parent.mkdir(parents=True)
        self.db_env.write_text(f"AGENT_DB_URI={URI}\n")
        self.db_env.chmod(0o644)
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        (bin_dir / "mongosh").write_text(FAKE_MONGOSH)
        (bin_dir / "mongosh").chmod(0o700)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join([str(bin_dir), str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
        }
        self.agent_files = [
            self.home / ".claude/CLAUDE.md", self.home / ".codex/AGENTS.md", self.home / ".gemini/AGENTS.md",
        ]
        # Written by earlier versions for Hermes, which is no longer part of the setup.
        self.old_skill = self.home / ".hermes/skills/shared-database/SKILL.md"

    def enroll(self, name="agent-vm1", **extra_env):
        # Fed on stdin to `bash -s`, exactly as setup-host-db.sh does over SSH.
        with ENROLL.open() as script:
            return subprocess.run(
                [BASH, "-s", "--", name], stdin=script, env={**self.env, **extra_env},
                capture_output=True, text=True, check=False,
            )

    def calls(self):
        path = self.home / "mongosh-calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_the_rules_alone_refresh_the_command_and_write_nothing_to_the_database(self):
        result = subprocess.run([BASH, str(ENROLL), "--rules", "agent-vm1"], env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / "mongosh-calls.jsonl").exists())
        self.assertTrue(os.access(self.home / ".local/bin/agent-db", os.X_OK))      # the rules name what this version of it can do
        self.assertNotIn(PASSWORD, (self.home / ".local/bin/agent-db").read_text())
        for path in self.agent_files:
            self.assertIn("This VM is `agent-vm1`", path.read_text())
            self.assertNotIn(PASSWORD, path.read_text())

    def test_the_short_ways_pass_words_as_data_and_everything_else_to_mongosh(self):
        subprocess.run([BASH, str(ENROLL), "--rules", "agent-vm1"], env=self.env, capture_output=True, check=True)

        def run(*args, **env):
            return subprocess.run([BASH, str(self.home / ".local/bin/agent-db"), *args], env={**self.env, **env}, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, check=False).returncode
        nasty = "it's `done`\"); db.worklog.drop(); (\"$HOME"
        self.assertEqual(run("done", "Rest rudel", nasty, "and more", CLAUDECODE="1"), 0)
        self.assertEqual(run("log", "two", "words", CODEX_HOME="x"), 0)
        self.assertEqual(run("claim", "a:b", AGENT_NAME="antigravity"), 0)
        self.assertEqual(run("--eval", "1 + 1", "--json=relaxed"), 0)
        done, log, claim, other = self.calls()
        self.assertEqual(done["said"], {"TODO": "done", "WHO": "claude-code", "FIRST": "Rest rudel", "REST": nasty + " and more"})
        self.assertNotIn("drop", " ".join(done["args"]))                           # what is said never becomes part of the program
        self.assertEqual(log["said"], {"TODO": "log", "WHO": "codex", "FIRST": "two", "REST": "words"})
        self.assertEqual((claim["said"]["FIRST"], claim["said"]["WHO"]), ("a:b", "antigravity"))
        self.assertEqual(other["args"], [URI, "--quiet", "--eval", "1 + 1", "--json=relaxed"])
        for wrong in (("done", "project"), ("done",), ("claim",), ("claim", "a", "b")):
            self.assertEqual(run(*wrong), 1, wrong)
        self.assertEqual(len(self.calls()), 4)

    def test_enrolls_when_fed_over_stdin(self):
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.db_env.stat().st_mode & 0o777, 0o600)
        self.assertTrue(os.access(self.home / ".local/bin/agent-db", os.X_OK))
        (call,) = self.calls()
        self.assertEqual(call["args"][0], URI)
        self.assertIn("db.worklog.insertOne", call["args"][-1])
        self.assertEqual(call["stdin"], "", "mongosh must not swallow the script that arrives on stdin")
        for path in self.agent_files:
            text = path.read_text()
            self.assertIn("This VM is `agent-vm1`", text)
            self.assertIn("agent-db log WORDS", text)
            self.assertTrue(text.rstrip().endswith(END))
        self.assertFalse(self.old_skill.exists())
        self.assertNotIn(PASSWORD, result.stdout + result.stderr + "".join(p.read_text() for p in self.agent_files))

    def test_removes_the_hermes_skill_of_earlier_versions_and_only_that(self):
        self.old_skill.parent.mkdir(parents=True)
        self.old_skill.write_text("---\nname: shared-database\n---\nold\n")
        soul = self.home / ".hermes/SOUL.md"
        soul.write_text("Hermes' own file.\n")
        self.assertEqual(self.enroll().returncode, 0)
        self.assertFalse(self.old_skill.parent.exists())
        self.assertEqual(soul.read_text(), "Hermes' own file.\n")

    def test_rerun_replaces_the_block_and_keeps_everything_else(self):
        claude = self.agent_files[0]
        claude.parent.mkdir()
        claude.write_text(f"# My rules\n\nAlways run the tests.\n\n{BEGIN} (old) -->\nOLD TEXT\n{END}\n\n## Later section\n")
        self.assertEqual(self.enroll().returncode, 0)
        first = claude.read_text()
        self.assertTrue(first.startswith("# My rules\n\nAlways run the tests.\n\n## Later section\n\n" + BEGIN))
        self.assertNotIn("OLD TEXT", first)
        self.assertEqual(first.count(BEGIN), 1)
        self.assertEqual(self.enroll().returncode, 0)
        self.assertEqual(claude.read_text(), first, "a rerun must not grow the file")

    def test_symlinked_instruction_file_stays_a_symlink(self):
        target = self.home / "dotfiles/CLAUDE.md"
        target.parent.mkdir()
        target.write_text("From my dotfiles.\n")
        claude = self.agent_files[0]
        claude.parent.mkdir()
        claude.symlink_to(target)
        self.assertEqual(self.enroll().returncode, 0)
        self.assertTrue(claude.is_symlink())
        self.assertTrue(target.read_text().startswith("From my dotfiles.\n\n" + BEGIN))

    def test_unreachable_database_fails_before_any_agent_is_told(self):
        result = self.enroll(FAKE_DB_DOWN="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not write to the shared database", result.stderr)
        self.assertNotIn("OUTPUT-THAT-MUST-NOT-BE-LOGGED", result.stdout + result.stderr)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        self.assertFalse(any(path.exists() for path in self.agent_files))

    def test_missing_login_is_reported_without_calling_mongosh(self):
        self.db_env.unlink()
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--add-vm agent-vm1", result.stderr)
        self.assertEqual(self.calls(), [])

    @unittest.skipIf(shutil.which("mongosh", path="/usr/bin:/bin"), "a real mongosh is installed system-wide")
    def test_missing_mongosh_points_to_the_vm_setup(self):
        (self.home / "bin/mongosh").unlink()
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("setup-agent-vm.sh", result.stderr)
        self.assertFalse((self.home / ".local/bin/agent-db").exists())

    def test_unsafe_vm_name_never_reaches_the_database(self):
        result = self.enroll("x'}); db.dropDatabase(); ({a:'")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_agent_db_passes_arguments_through_and_explains_a_missing_login(self):
        self.assertEqual(self.enroll().returncode, 0)
        agent_db = [BASH, str(self.home / ".local/bin/agent-db")]
        result = subprocess.run(
            [*agent_db, "--json=relaxed", "--eval", "db.worklog.find()"], env=self.env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[-1]["args"], [URI, "--quiet", "--json=relaxed", "--eval", "db.worklog.find()"])
        self.db_env.unlink()
        result = subprocess.run(agent_db, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--add-vm", result.stderr)


if __name__ == "__main__":
    unittest.main()
