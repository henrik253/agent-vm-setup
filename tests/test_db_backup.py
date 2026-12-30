"""tools/agent-db-backup: the nightly backup of the shared database, with a fake gh whose "GitHub" is a bare repo on disk and a
fake agent-db that writes what dump.js would write. (The export and the restore themselves need a MongoDB: try them by hand.)"""

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKUP = ROOT / "tools/agent-db-backup/agent_db_backup.sh"

FAKE_GH = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo "$*" >>"$FAKE/calls"
    case "$1 $2" in
      "api user") [[ ! -e $FAKE/signed-out ]] && echo someone ;;
      "repo create") git init --quiet --bare -b main "$FAKE/agent-db-backup.git" ;;
      "repo view")
        [[ -d $FAKE/agent-db-backup.git ]] || exit 1
        case "$*" in *visibility*) cat "$FAKE/visibility" 2>/dev/null || echo PRIVATE ;; *) echo "file://$FAKE/agent-db-backup.git" ;; esac ;;
      *) exit 1 ;;
    esac
""")
FAKE_DB = textwrap.dedent("""\
    #!/usr/bin/env bash
    if [[ $1 == --eval ]]; then echo "$2 WHY=$WHY" >>"$FAKE/worklog"; exit; fi
    [[ ! -e $FAKE/db-down ]] || { echo "MongoServerSelectionError: no answer"; exit 1; }
    mkdir -p "$AGENT_DB_BACKUP_DIR/agents"
    cp "$FAKE/data" "$AGENT_DB_BACKUP_DIR/agents/worklog.jsonl"
    echo "$(wc -l <"$FAKE/data") documents in 1 collections"
""")


class BackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home, self.fake, tools = (Path(temp.name) / part for part in ("home", "fake", "bin"))
        for folder in (self.home, self.fake, tools):
            folder.mkdir()
        for name, text in (("gh", FAKE_GH), ("agent-db", FAKE_DB)):
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        self.env = {"HOME": str(self.home), "FAKE": str(self.fake), "PATH": f"{tools}:{os.environ['PATH']}", "GIT_CONFIG_NOSYSTEM": "1"}
        for key, value in (("user.name", "Test"), ("user.email", "test@example.com")):
            subprocess.run(["git", "config", "--global", key, value], env=self.env, check=True)
        (self.fake / "data").write_text("{\"_id\":1}\n")

    def run_backup(self, *args, **env):
        return subprocess.run(["bash", str(BACKUP), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=60)

    def github(self, *args):
        return subprocess.run(["git", "--git-dir", str(self.fake / "agent-db-backup.git"), *args], capture_output=True, text=True, check=True).stdout

    def test_each_night_is_one_commit_and_a_night_without_a_change_is_none(self):
        done = self.run_backup()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("repo create someone/agent-db-backup --private", (self.fake / "calls").read_text())
        self.assertEqual(self.run_backup().returncode, 3)
        (self.fake / "data").write_text("{\"_id\":1}\n{\"_id\":2}\n")
        self.assertEqual(self.run_backup().returncode, 0)
        self.assertEqual(len(self.github("log", "--oneline", "main").splitlines()), 2)
        self.assertEqual(self.github("show", "main:agents/worklog.jsonl"), "{\"_id\":1}\n{\"_id\":2}\n")
        self.assertFalse((self.fake / "worklog").exists(), "a good night writes no worklog entry")

    def test_what_a_broken_run_left_and_what_another_vm_pushed_do_no_harm(self):
        self.assertEqual(self.run_backup().returncode, 0)
        (self.home / "agent-db-backup/agents/half.jsonl.new").write_text("half")
        other = self.home / "other"
        subprocess.run(["git", "clone", "-q", str(self.fake / "agent-db-backup.git"), str(other)], env=self.env, check=True)
        (other / "agents/worklog.jsonl").write_text("theirs\n")
        subprocess.run("git commit -qam theirs && git push -q", shell=True, cwd=other, env=self.env, check=True)
        self.assertEqual(self.run_backup().returncode, 0)
        self.assertEqual(self.github("ls-tree", "-r", "--name-only", "main").split(), ["agents/worklog.jsonl"])
        self.assertEqual(len(self.github("log", "--oneline", "main").splitlines()), 3)

    def test_nothing_goes_to_a_repo_others_can_read(self):
        self.assertEqual(self.run_backup().returncode, 0)
        (self.fake / "visibility").write_text("PUBLIC\n")
        (self.fake / "data").write_text("new\n")
        done = self.run_backup()
        self.assertEqual(done.returncode, 1)
        self.assertIn("not private", (self.fake / "worklog").read_text())
        self.assertNotIn("new", self.github("show", "main:agents/worklog.jsonl"))

    def test_a_failure_is_said_in_the_worklog(self):
        (self.fake / "db-down").touch()
        self.assertEqual(self.run_backup().returncode, 1)
        self.assertIn("the export stopped", (self.fake / "worklog").read_text())
        (self.fake / "signed-out").touch()
        self.assertEqual(self.run_backup().returncode, 1)

    def test_another_repo_in_its_place_is_left_alone(self):
        subprocess.run(["git", "init", "-q", str(self.home / "agent-db-backup")], env=self.env, check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://example.org/someone/work.git"], cwd=self.home / "agent-db-backup", env=self.env, check=True)
        (self.home / "agent-db-backup/mine.txt").write_text("mine")
        self.assertEqual(self.run_backup().returncode, 1)
        self.assertEqual((self.home / "agent-db-backup/mine.txt").read_text(), "mine")

    def test_a_restore_goes_to_the_vms_own_database_and_fetches_the_backup(self):
        done = self.run_backup("--restore")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no login for the shared database", done.stderr)
        self.assertEqual(self.run_backup().returncode, 0)
        (self.home / ".config/agent-vm").mkdir(parents=True)
        (self.home / ".config/agent-vm/db.env").write_text("AGENT_DB_URI=mongodb://vm:word@host/agents?authSource=admin\n")
        tools = Path(self.env["PATH"].split(":")[0])
        (tools / "mongosh").write_text('#!/usr/bin/env bash\necho "$*" >"$FAKE/mongosh"\necho "$AGENT_DB_RESTORE_URI $AGENT_DB_BACKUP_DIR" >"$FAKE/where"\n')
        (tools / "mongosh").chmod(0o755)
        self.assertIn("no backup", self.run_backup("--restore").stderr)                 # nothing half there is loaded
        (self.home / "agent-db-backup/agents/_about.json").write_text("{}")
        self.assertEqual(self.run_backup("--restore").returncode, 0)
        self.assertEqual((self.fake / "where").read_text(), f"mongodb://vm:word@host/agents?authSource=admin {self.home}/agent-db-backup\n")
        self.assertNotIn("word", (self.fake / "mongosh").read_text())                   # a login never stands in a command
        backup, other = self.home / "agent-db-backup", self.home / "other"
        subprocess.run("git add -A && git commit -qm 'Backup of the first night' && git push -q", shell=True, cwd=backup, env=self.env, check=True)
        subprocess.run(["git", "clone", "-q", str(self.fake / "agent-db-backup.git"), str(other)], env=self.env, check=True)
        subprocess.run("echo new >agents/worklog.jsonl && git commit -qam 'Backup of the second night' && git push -q", shell=True, cwd=other, env=self.env, check=True)
        self.assertRegex(self.run_backup("--restore").stdout, r"Loading the backup of \d{4}-\d\d-\d\d: Backup of the second night")
        self.assertEqual((backup / "agents/worklog.jsonl").read_text(), "new\n")
        subprocess.run(["git", "checkout", "-q", "HEAD~1"], cwd=backup, env=self.env, check=True)
        self.assertIn("Backup of the first night", self.run_backup("--restore").stdout, "the night somebody has chosen")
        self.run_backup("--restore", AGENT_DB_RESTORE_URI="mongodb://elsewhere/")
        self.assertIn("mongodb://elsewhere/ ", (self.fake / "where").read_text())


if __name__ == "__main__":
    unittest.main()
