"""What a tested release does for the memory on an enrolled VM: it runs setup_jobs from the release (scripts/update_vm.py),
here in a temporary home, with a systemd that only writes down what it was asked."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKE = """#!/usr/bin/env bash
echo "${0##*/} $*" >>"$HOME/asked"
[[ ${0##*/} != loginctl ]] || echo yes
"""


@unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "needs jq and bash")
class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        fakes = Path(temp.name) / "fakes"
        for folder in (self.home / ".local/bin", fakes):
            folder.mkdir(parents=True)
        for name in ("systemctl", "systemd-analyze", "loginctl", "sudo", "claude", "codex", "gh"):
            (fakes / name).write_text(FAKE)
            (fakes / name).chmod(0o755)
        (self.home / ".local/bin/agent-mail-mcp").write_text("#!/bin/sh\n")
        (self.home / ".local/bin/agent-mail-mcp").chmod(0o755)
        self.env = {"HOME": str(self.home), "USER": "someone", "PATH": f"{self.home}/.local/bin:{fakes}:{os.environ['PATH']}"}

    def release(self, code=0, **more):
        done = subprocess.run(["bash", "-c", "source ./setup-agent-vm.sh; setup_jobs"], cwd=ROOT, env={**self.env, **more}, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout

    def run_here(self, *command):
        return subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=60)

    def test_a_release_brings_the_whole_memory_tool_and_its_job(self):
        self.release()
        self.assertIn("agent-vault find WORDS", self.run_here("agent-vault").stdout)
        self.assertRegex(self.run_here("agent-vault-mcp", "--version").stdout, r"^\d+\.\d+\.\d+$")
        self.assertIn("No vault look-ups", self.run_here("agent-vault-cost").stdout)
        for part in ("start", "changes", "tidy", "said"):
            self.assertNotIn("No such file", self.run_here("agent-vault", part, "--help").stderr, part)
        job = json.loads((self.home / ".config/agent-jobs/vault-tidy.json").read_text())
        for command in job["commands"]:
            self.assertTrue(command == "agent-db" or shutil.which(command, path=self.env["PATH"]), command)
        self.assertIn("enable --now agent-job-vault-tidy.timer", (self.home / "asked").read_text())
        self.assertNotIn("sudo", (self.home / "asked").read_text())
        self.assertIn("agent-vault-cost --misses", self.run_here("agent-vault", "cost", "--help").stdout)
        next((self.home / ".local").rglob("vault_start.py")).unlink()                      # as a release that was taken back leaves it
        old = self.run_here("agent-vault", "find", "boat")
        self.assertEqual((old.returncode, old.stdout), (1, ""))
        self.assertIn("./setup-agent-vm.sh --memory", old.stderr)
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists(), "no vault here, so no rules about one")
        self.assertFalse((self.home / ".claude/settings.json").exists(), "and nothing to show when a session starts")

    def test_the_jobs_a_vm_has_chosen_stay_through_later_releases(self):
        jobs = lambda: sorted(file.stem for file in (self.home / ".config/agent-jobs").glob("*.json"))  # noqa: E731
        units = self.home / ".config/systemd/user"
        units.mkdir(parents=True)
        (units / "agent-job-vault-tidy.timer").write_text("[Timer]\nOnCalendar=Sun *-*-* 04:00:00\n")      # as an earlier version left it
        (self.home / ".config/agent-jobs").mkdir(parents=True)
        (self.home / ".config/agent-jobs/enabled").write_text("vault-tidy ")
        self.release()
        self.assertIn("OnCalendar=*-*-* 03:20:00", (units / "agent-job-vault-tidy.timer").read_text(), "the updater of a VM restarts the timers it knew before")
        for chosen in ({"AGENT_JOBS": "inbox-check db-backup"}, {}, {}):
            self.assertNotIn("Removed", self.release(**chosen))
            self.assertEqual(jobs(), ["db-backup", "inbox-check", "vault-tidy"])
        (Path(self.env["PATH"].split(":")[1]) / "systemd-analyze").write_text("#!/bin/sh\nexit 1\n")
        chosen = (self.home / ".config/agent-jobs/enabled").read_text()
        self.release(code=1, AGENT_JOBS="inbox-check")                                   # a run that breaks off
        self.assertEqual((self.home / ".config/agent-jobs/enabled").read_text(), chosen, "is not the new choice")
        (Path(self.env["PATH"].split(":")[1]) / "systemd-analyze").write_text(FAKE)
        self.release()
        self.assertEqual(jobs(), ["db-backup", "inbox-check", "vault-tidy"])
        self.assertIn("Removed the job db-backup", self.release(AGENT_JOBS=""))
        self.release()
        self.assertEqual(jobs(), ["vault-tidy"])
        self.assertEqual([file.name for file in (self.home / ".local/bin").glob("agent-job*")], ["agent-job"])

    def test_the_agents_rules_come_with_it_where_the_vault_and_the_login_are(self):
        subprocess.run(["git", "init", "-q", str(self.home / "vault")], check=True)
        (self.home / ".config/agent-vm").mkdir(parents=True)
        (self.home / ".config/agent-vm/db.env").write_text("AGENT_DB_URI=mongodb://x\n")
        (self.home / ".claude").mkdir()
        (self.home / ".claude/CLAUDE.md").write_text("# Mine\n")
        self.release()
        first = (self.home / ".claude/CLAUDE.md").read_text()
        self.release()
        text = (self.home / ".claude/CLAUDE.md").read_text()
        self.assertEqual(text, first, "a second release changes nothing")
        self.assertTrue(text.startswith("# Mine\n"))
        self.assertEqual((text.count("## Your memory"), text.count("## Shared database")), (1, 1))
        self.assertIn("## Your memory", (self.home / ".codex/AGENTS.md").read_text())
        [entry] = json.loads((self.home / ".claude/settings.json").read_text())["hooks"]["SessionStart"]
        page = subprocess.run(["bash", "-c", entry["hooks"][0]["command"]], env=self.env, input='{"source": "startup"}', capture_output=True, text=True, timeout=60)
        self.assertEqual((page.returncode, page.stderr), (0, ""))
        self.assertIn("agent-vault find", page.stdout)


if __name__ == "__main__":
    unittest.main()
