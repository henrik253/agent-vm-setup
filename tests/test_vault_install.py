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

    def release(self):
        done = subprocess.run(["bash", "-c", "source ./setup-agent-vm.sh; setup_jobs"], cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def run_here(self, *command):
        return subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=60)

    def test_a_release_brings_the_whole_memory_tool_and_its_job(self):
        self.release()
        self.assertIn("agent-vault find WORDS", self.run_here("agent-vault").stdout)
        self.assertRegex(self.run_here("agent-vault-mcp", "--version").stdout, r"^\d+\.\d+\.\d+$")
        self.assertIn("No vault look-ups", self.run_here("agent-vault-cost").stdout)
        for part in ("start", "changes", "care", "said"):
            self.assertNotIn("No such file", self.run_here("agent-vault", part, "--help").stderr, part)
        job = json.loads((self.home / ".config/agent-jobs/vault-care.json").read_text())
        for command in job["commands"]:
            self.assertTrue(command == "agent-db" or shutil.which(command, path=self.env["PATH"]), command)
        self.assertIn("enable --now agent-job-vault-care.timer", (self.home / "asked").read_text())
        self.assertNotIn("sudo", (self.home / "asked").read_text())
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists(), "no vault here, so no rules about one")
        self.assertFalse((self.home / ".claude/settings.json").exists(), "and nothing to show when a session starts")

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
