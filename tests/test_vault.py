"""scripts/enroll-vm-vault.sh, with a fake gh whose "GitHub" is a bare repo on disk."""

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENROLL = ROOT / "scripts/enroll-vm-vault.sh"

FAKE_GH = textwrap.dedent('''\
    #!/usr/bin/env bash
    echo "$*" >>"$FAKE/calls"
    case "$1 $2" in
      "auth status") [[ ! -e $FAKE/signed-out ]] ;;
      "api user") echo someone ;;
      "repo create") git init --quiet --bare -b main "$FAKE/remote.git" ;;
      "repo clone") git clone --quiet "$FAKE/remote.git" "$4" ;;
      "repo view")
        [[ -d $FAKE/remote.git ]] || exit 1
        case "$*" in *visibility*) cat "$FAKE/visibility" 2>/dev/null || echo PRIVATE ;; *) echo "$FAKE/remote.git" ;; esac ;;
      *) exit 1 ;;
    esac
''')


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.fake = Path(self.tmp.name) / "fake"
        bin_dir = Path(self.tmp.name) / "bin"
        for folder in (self.home, self.fake, bin_dir):
            folder.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        self.env = {"HOME": str(self.home), "FAKE": str(self.fake), "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "config", "--global", "user.name", "Test"], env=self.env, check=True)
        subprocess.run(["git", "config", "--global", "user.email", "test@example.com"], env=self.env, check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, name="agent-vm9"):
        return subprocess.run(["bash", "-s", "--", name], input=ENROLL.read_text(), env=self.env,
                              capture_output=True, text=True)

    def test_creates_a_private_repo_pushes_and_tells_the_agents(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.fake / "calls").read_text()
        self.assertIn("repo create someone/agent-vm9-vault --private", calls)
        log = subprocess.run(["git", "--git-dir", str(self.fake / "remote.git"), "ls-tree", "-r", "--name-only", "main"],
                             capture_output=True, text=True, check=True).stdout.split()
        self.assertIn("index.md", log)
        self.assertIn(".obsidian/app.json", log)
        self.assertIn("thoughts/.gitkeep", log)
        self.assertIn("ask (the everyday words", (self.home / "vault/README.md").read_text())
        for file in (".claude/CLAUDE.md", ".codex/AGENTS.md", ".gemini/AGENTS.md"):
            self.assertIn("~/vault", (self.home / file).read_text())

    def test_rerun_keeps_notes_and_other_instructions_and_creates_nothing_twice(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude/CLAUDE.md").write_text("# Mine\n\nkeep this\n")
        self.assertEqual(self.run_script().returncode, 0)
        (self.home / "vault/notes/site.md").write_text("learned\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.fake / "calls").read_text().count("repo create"), 1)
        self.assertEqual((self.home / "vault/notes/site.md").read_text(), "learned\n")
        text = (self.home / ".claude/CLAUDE.md").read_text()
        self.assertIn("keep this", text)
        self.assertEqual(text.count("## Your memory"), 1)

    def test_what_agents_commit_is_told_from_what_the_person_commits(self):
        subprocess.run(["git", "init", "-q", str(self.home / "shared-vault")], check=True)
        for _ in range(2):                                              # a second run does not mark twice
            self.assertEqual(self.run_script().returncode, 0)
        for root in ("vault", "shared-vault"):
            asked = [subprocess.run(["git", "-C", str(self.home / root), "config", what], env=self.env, capture_output=True, text=True).stdout.strip()
                     for what in ("user.email", "user.name")]
            self.assertEqual(asked, ["test+agent@example.com", "agent-vm9"])
        authors = subprocess.run(["git", "-C", str(self.home / "vault"), "log", "--format=%ae"], env=self.env, capture_output=True, text=True).stdout.split()
        self.assertEqual(set(authors), {"test+agent@example.com"})

    def test_the_installed_tool_shows_the_start_page_and_brings_back_claudes_memory(self):
        tool = self.home / ".local/bin/agent-vault"
        tool.parent.mkdir(parents=True)
        tool.write_text(f'#!/bin/sh\necho "$*" >>"{self.fake}/tool"\n')
        tool.chmod(0o755)
        used = lambda: (self.fake / "tool").read_text().splitlines()  # noqa: E731
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(used(), ["start --install"], "a new vault has no memory to bring back")
        subprocess.run(["bash", str(ENROLL), "--rules", "agent-vm9"], env=self.env, check=True, capture_output=True)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertNotIn("tidy --restore", used(), "what Claude Code has forgotten here since stays forgotten")
        subprocess.run(["rm", "-rf", str(self.home / "vault")], check=True)
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(used()[3:], ["start --install", "tidy --restore"], "a new machine")
        subprocess.run(["rm", "-rf", str(self.home / "vault")], check=True)
        (self.fake / "visibility").write_text("PUBLIC\n")
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assertEqual(len(used()), 5, "it stopped after it had fetched the vault")
        (self.fake / "visibility").unlink()
        for _ in range(2):
            self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(used()[5:], ["start --install", "tidy --restore", "start --install"], "the next run brings the memory back, once")

    def test_text_nobody_has_committed_is_not_taken_for_an_agents(self):
        self.assertEqual(self.run_script().returncode, 0)
        (self.home / "vault/notes/his.md").write_text("his words\n")
        (self.home / "vault/README.md").unlink()                          # this one the script writes again
        self.assertEqual(self.run_script().returncode, 0)
        log = subprocess.run(["git", "-C", str(self.home / "vault"), "log", "--format=%an <%ae> %s"], env=self.env, capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(log[1], "unsaved text <test+unsaved@example.com> Unsaved text in 2 files")
        self.assertTrue(log[0].startswith("agent-vm9 <test+agent@example.com>"), log[0])

    def test_the_rules_alone_need_no_github_and_change_nothing_else(self):
        def rules():
            return subprocess.run(["bash", str(ENROLL), "--rules", "agent-vm9"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(rules().returncode, 0, "a VM without a vault gets no rules about one")
        self.assertFalse((self.home / ".claude").exists())
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.home / "vault")], env=self.env, check=True)
        (self.home / ".claude").mkdir()
        (self.home / ".claude/CLAUDE.md").write_text("# Mine\n")
        result = rules()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.fake / "calls").exists(), "gh was not asked")
        self.assertEqual([path.name for path in (self.home / "vault").iterdir()], [".git"])
        for file in (".claude/CLAUDE.md", ".codex/AGENTS.md", ".gemini/AGENTS.md"):
            self.assertIn("(`agent-vm9`)", (self.home / file).read_text())
        self.assertTrue((self.home / ".claude/CLAUDE.md").read_text().startswith("# Mine\n"))

    def test_a_block_that_lost_its_last_line_takes_nothing_of_the_person_with_it(self):
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.home / "vault")], env=self.env, check=True)
        for script in ("enroll-vm-vault.sh", "enroll-vm-db.sh"):
            def rules():
                return subprocess.run(["bash", str(ENROLL.with_name(script)), "--rules", "agent-vm9"], env=self.env, capture_output=True, text=True)
            self.assertEqual(rules().returncode, 0)
            file, end = self.home / ".claude/CLAUDE.md", next(line for line in ENROLL.with_name(script).read_text().splitlines() if line.startswith("end=")).split("'")[1]
            torn = file.read_text().replace(end + "\n", "") + "# Mine, below it\n"
            file.write_text(torn)
            result = rules()
            self.assertEqual((result.returncode, file.read_text()), (0, torn))
            self.assertIn("has lost its last line", result.stderr)
            file.unlink()

    def test_a_new_vm_fetches_the_vault_from_github(self):
        self.assertEqual(self.run_script().returncode, 0)
        vault = self.home / "vault"
        (vault / "notes/kept.md").write_text("from before\n")
        subprocess.run("git add -A && git commit -qm note && git push -q", shell=True, cwd=vault, env=self.env, check=True)
        subprocess.run(["rm", "-rf", str(vault)], check=True)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((vault / "notes/kept.md").read_text(), "from before\n")

    def test_never_pushes_to_a_repo_that_is_not_private(self):
        self.assertEqual(self.run_script().returncode, 0)
        (self.fake / "visibility").write_text("PUBLIC\n")
        (self.home / "vault/notes/new.md").write_text("x\n")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not private", result.stderr)
        tree = subprocess.run(["git", "--git-dir", str(self.fake / "remote.git"), "ls-tree", "-r", "--name-only", "main"],
                              capture_output=True, text=True, check=True).stdout
        self.assertNotIn("notes/new.md", tree)

    def test_without_gh_sign_in_nothing_is_created(self):
        (self.fake / "signed-out").touch()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.home / "vault").exists())

    def test_unsafe_vm_name_is_refused(self):
        self.assertNotEqual(self.run_script("x; rm -rf ~").returncode, 0)


if __name__ == "__main__":
    unittest.main()
