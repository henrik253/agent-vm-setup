"""tools/agent-vault/vault_changes.py, vault_start.py and vault_said.py: what the person changed in the notes, what a session is
shown when it starts, and what was said in the chats."""

import contextlib
import fcntl
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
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


changes, start, said = load("vault_changes"), load("vault_start"), load("vault_said")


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

    def test_a_section_on_a_closed_topic_is_left_out_of_a_note_that_is_shown(self):
        output(changes.main)
        note = "# A\n\nThe door.\n\n## The secretword plan\n\nSell it for 500.\n\n## Rest\n\nThe wall.\n"
        for says, text in (("starts", note), ("closed", note.replace("500", "600")), ("both", note.replace("500", "700").replace("The wall.", "The wall is dry."))):
            (self.phone / "plan.md").write_text(text)
            self.git(self.phone, "add", "-A")
            self.git(self.phone, "commit", "-qm", says, mail="person@example.com"), self.git(self.phone, "push", "-q")
            shown = output(changes.main)[1]
            self.assertIn(f": {says}  (", shown)
            for hidden in ("Sell it", "500", "600", "700", "secretword"):
                self.assertNotIn(hidden, shown, says)
            self.assertEqual("1 file(s) on a closed topic" in shown, says == "closed", "he hears that something changed there, not what")
        self.assertIn("-The wall.\n+The wall is dry.", shown)

    def test_a_note_the_person_renames_shows_no_section_on_a_closed_topic(self):
        output(changes.main)
        note, was = "# A\n\nThe door.\n\n## The secretword plan\n\nSell it for 500.\n\n## Rest\n\n" + "".join(f"Wall {n}.\n" for n in range(12)), ""
        for says, name, text in (("starts", "plan.md", note), ("renames", 'the "big" plan.md', note), ("renames and corrects", "boat.md", note.replace("Wall 3.", "Wall three.")),
                                 ("closes", "secretword.md", note), ("opens", "open.md", note)):
            if was:
                self.git(self.phone, "mv", was, name)
            (self.phone / name).write_text(text)
            self.git(self.phone, "add", "-A")
            self.git(self.phone, "commit", "-qm", says, mail="person@example.com"), self.git(self.phone, "push", "-q")
            was, shown = name, output(changes.main)[1]
            self.assertIn(f": {says}  (", shown)
            for hidden in ("Sell it", "500", "secretword"):
                self.assertNotIn(hidden, shown, says)
            self.assertEqual("1 file(s) on a closed topic" in shown, says in ("closes", "opens"), says)
            self.assertEqual("Wall 9" in shown, says == "starts", says)
            if says == "renames and corrects":
                self.assertIn('renamed: the "big" plan.md -> boat.md\n', shown)
                self.assertIn("-Wall 3.\n+Wall three.", shown)

    def test_a_note_in_another_encoding_hides_no_later_change(self):
        output(changes.main)
        for text in (b"The caf\xe9 opens.\n", b"The caf\xe9 opens.\nSTOP.\n"):
            (self.phone / "a.md").write_bytes(text)
            self.git(self.phone, "commit", "-qam", "his", mail="person@example.com"), self.git(self.phone, "push", "-q")
            code, shown = output(changes.main)
            self.assertEqual(code, 0)
        self.assertIn("+STOP.", shown)

    def test_while_a_session_saves_the_folder_is_left_alone(self):
        output(changes.main)
        (self.phone / "a.md").write_text("one\nhis line\n")
        self.git(self.phone, "commit", "-qam", "his", mail="person@example.com"), self.git(self.phone, "push", "-q")
        with (self.vault / ".git/agent-vault.lock").open("a") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            self.assertIn("could not be brought up to date: a session is saving a note", output(changes.main)[1])
            self.assertEqual((self.vault / "a.md").read_text(), "one\n")
        self.git(self.vault, "fetch", "-q")
        changes.Changes(self.vault).follow()
        self.assertEqual((self.vault / "a.md").read_text(), "one\nhis line\n")

    def test_text_nobody_had_committed_is_shown_and_not_called_the_persons(self):
        output(changes.main)
        (self.vault / "a.md").write_text("one\nperhaps his words\n")
        self.git(self.vault, "commit", "-qam", "Unsaved text in a.md", "--author=unsaved text <vm+unsaved@example.com>")
        self.git(self.vault, "push", "-q")
        with unittest.mock.patch.object(start, "load", side_effect=lambda name: changes if name == "vault_changes" else load(name)):
            self.assertEqual(start.written(self.vault), "Changed in ~/vault without a commit, by an agent that forgot or by the person in Obsidian: a.md. "
                             "`agent-vault changes` shows it; commit what is not committed yet, and push.")
        text = output(changes.main)[1]
        self.assertIn("+perhaps his words", text)
        self.assertIn("judge by the words", text)
        self.assertNotIn("are the person's words", text)

    def test_commits_github_does_not_have_are_named(self):
        output(changes.main)
        (self.vault / "a.md").write_text("two\n")
        self.git(self.vault, "commit", "-qam", "mine")
        (self.phone / "b.md").write_text("b\n")
        self.git(self.phone, "add", "-A")
        self.git(self.phone, "commit", "-qm", "his", mail="person@example.com")
        self.git(self.phone, "push", "-q")
        self.assertIn("pull --rebase", output(changes.main)[1])

    def test_a_session_starts_with_how_things_stand_and_uses_up_no_news(self):
        output(changes.main)
        (self.phone / "a.md").write_text("one\nplease do it differently\n")
        self.git(self.phone, "commit", "-qam", "his comment", mail="person@example.com")
        self.git(self.phone, "push", "-q")
        home = self.vault.parent
        (home / ".local/bin").mkdir(parents=True)
        (home / ".local/bin/agent-db").write_text("#!/usr/bin/env bash\n[[ $1 == log ]] || exit 1\necho '2026-12-29 22:00 vm2 codex, boat: painted it'\necho '2026-12-29 21:00 vm2 codex, x: about secretword'\n")
        (home / ".local/bin/agent-db").chmod(0o755)
        for day, name in ((28, "old"), (29, "boat")):
            (self.vault / "projects").mkdir(exist_ok=True)
            (self.vault / f"projects/{name}.md").write_text(f"---\nsummary: Where the {name} stands.\nupdated: 2026-12-{day}\n---\n\nx\n")
        env = {**os.environ, "HOME": str(home), "AGENT_VAULT": str(self.vault), "AGENT_SHARED_VAULT": str(home / "none")}

        def run(*args, cwd="/somewhere"):
            return subprocess.run(["python3", "-I", str(ROOT / "tools/agent-vault/vault_start.py"), *args], env=env, capture_output=True, text=True,
                                  input=json.dumps({"cwd": cwd, "source": "compact"}), check=True).stdout
        text = run("--hook")
        self.assertEqual(text, run())
        self.assertIn('1 commit, the last on', text)
        self.assertIn('"his comment"', text)
        self.assertIn("vm2 codex, boat: painted it", text)
        self.assertLess(text.index("projects/boat.md"), text.index("projects/old.md"))
        self.assertNotIn("secretword", text)
        self.assertIn("please do it", (self.vault / "a.md").read_text(), "the folder is up to date")
        self.assertEqual(output(changes.main)[0], 0)                                    # the news is still there for the agent
        self.assertNotIn("GitHub lacks", run())
        self.assertNotIn("without a commit", run(), "somebody is writing just now")
        ago = datetime.now().timestamp() - 900
        for name in ("old", "boat"):
            os.utime(self.vault / f"projects/{name}.md", (ago, ago))
        text = run()
        self.assertNotIn("The person has written", text, "it can be an agent that forgot")
        self.assertIn("Changed in ~/vault without a commit, by an agent that forgot or by the person in Obsidian: projects/boat.md, projects/old.md. `agent-vault changes` shows it", text)
        state = home / ".local/state/vault-tidy/state.json"
        state.parent.mkdir(parents=True)
        today, before = f"{datetime.now():%Y-%m-%d}", f"{datetime.now() - timedelta(days=5):%Y-%m-%d}"
        for says, more in (("left 2 things it could not settle: `agent-vault tidy --last`", {"left": 2}), ("", {"left": 0}), ("", {"left": 2, "ran": before}),
                           ("went wrong 2 times in a row", {"failed": 2}), (f"has not run since {before}", {"left": 2, "looked": before})):
            state.write_text(json.dumps({"ran": today, "looked": today, **more}))
            line = next((line for line in run().splitlines() if line.startswith("The nightly care")), "")
            self.assertEqual((says in line, bool(line)), (True, bool(says)), more)
        self.git(self.vault, "commit", "-q", "--allow-empty", "-m", "stayed here")
        self.assertIn("~/vault has 1 commit that GitHub lacks", run())
        self.assertEqual(run("--hook", cwd=str(home / "agent-jobs/tidy")), "")
        (home / ".local/bin/agent-db").write_text("#!/bin/sh\nexit 1\n")
        self.git(self.vault, "remote", "set-url", "origin", str(home / "nowhere.git"))
        self.assertNotIn("did not answer: what was done", run(), "this VM has no login for the database")
        (home / ".config/agent-vm").mkdir(parents=True)
        (home / ".config/agent-vm/db.env").write_text("")
        for says in ("GitHub did not answer", "The shared database did not answer"):
            self.assertIn(says, run())
        self.vault.rename(home / "gone")
        self.assertEqual(run("--hook"), "\n")

    def test_the_start_hook_is_added_once_beside_others(self):
        file = self.vault.parent / "settings.json"
        file.write_text(json.dumps({"theme": "dark", "hooks": {"SessionStart": [{"matcher": "clear", "hooks": [{"type": "command", "command": "mine"}]}],
                                                              "Stop": [{"hooks": []}]}}))
        file.chmod(0o600)
        start.install(file)
        first = file.read_text()
        start.install(file)
        self.assertEqual(file.read_text(), first)
        data = json.loads(first)
        self.assertEqual([entry["hooks"][0]["command"] for entry in data["hooks"]["SessionStart"]], ["mine", start.COMMAND])
        self.assertEqual((data["theme"], data["hooks"]["Stop"], file.stat().st_mode & 0o777), ("dark", [{"hooks": []}], 0o600))
        mine = {"type": "command", "command": "~/bin/agent-vault-cost >>x"}
        old = {"type": "command", "command": 'exec "$HOME/.local/bin/agent-vault" start --hook', "timeout": 5}
        file.write_text(json.dumps({"hooks": {"SessionStart": [{"matcher": "clear", "hooks": [mine, old]}, {"hooks": [old]}]}}))
        start.install(file)
        ours = {"type": "command", "command": start.COMMAND, "timeout": 24}
        self.assertEqual(json.loads(file.read_text())["hooks"]["SessionStart"], [{"matcher": "clear", "hooks": [mine]}, {"hooks": [ours]}], "only our own hook is replaced")
        for text in ("", '{"hooks": null}', '{"hooks": {"SessionStart": null}}'):
            file.write_text(text)
            start.install(file)
            self.assertEqual(json.loads(file.read_text())["hooks"]["SessionStart"], [{"hooks": [ours]}])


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
        self.projects = self.base / "projects"
        self.folder = "".join(sign if sign.isalnum() else "-" for sign in str(self.base))      # as Claude Code names it
        self.chat = self.say("-workspace", rows)
        mine = {key: value for key, value in os.environ.items() if key != "CLAUDE_CODE_SESSION_ID"} | {"HOME": str(self.base)}
        for patch in (unittest.mock.patch.dict(os.environ, mine, clear=True),
                      *(unittest.mock.patch.object(said, name, value) for name, value in
                        (("SESSIONS", self.projects), ("VAULT", self.base / "none"), ("SHARED", self.base), ("KEPT", self.base / "state/said")))):
            patch.start()
            self.addCleanup(patch.stop)

    def say(self, below, rows, name="chat"):
        """A session file of a chat begun in that folder; a text alone is said by the person just now."""
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        file = self.projects / f"{self.folder}{below}" / f"{name}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a") as out:
            out.writelines(json.dumps(row if isinstance(row, dict) else {"type": "user", "timestamp": now, "message": {"content": row}}) + "\n" for row in rows)
        return file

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
        self.say("-workspace", ["the password for the shed:\n\nhunter2\nplease paint it", "take ghp_" + "a" * 36 + "\nand the roof", "x" * 9000])
        before = output(said.main, "--days", "9", "--all-chats")[1]
        self.assertIn("7 new messages", output(said.main, "--keep")[1])
        self.assertIn("0 new messages", output(said.main, "--keep")[1])
        self.assertEqual(before, output(said.main, "--days", "9", "--all-chats")[1])            # nothing is shown twice
        self.chat.unlink()
        self.assertIn("kettle", output(said.main, "--days", "9", "--all-chats", "--find", "kettle")[1])
        self.assertEqual(output(said.main, "--days", "1", "--all-chats", "--find", "kettle")[0], 3)
        files = [file for file in (self.base / "state/said").iterdir()]
        kept = "".join(file.read_text() for file in files)
        for wanted in ("please paint it", "and the roof", "x" * 4000):
            self.assertIn(wanted, kept)
        for unwanted in ("hunter2", "ghp_", "secretword", "x" * 4001):
            self.assertNotIn(unwanted, kept)
        self.assertEqual({file.stat().st_mode & 0o077 for file in files if file.suffix == ".jsonl"}, {0})
        with next(file for file in files if file.suffix == ".jsonl").open("a") as file:
            file.write('{"timestamp": "2026-12-3')                                           # a full disk cut it off
        self.assertIn("kettle", output(said.main, "--days", "9", "--all-chats", "--find", "kettle")[1])

    def test_every_chat_of_the_person_is_kept_and_no_run_of_a_job(self):
        self.say("-workspace-boat", ["Said beside the boat."], "boat")
        self.say("", ["[Image #1] this bill is wrong", "# My plan\n\nSell the boat.", "[Image: source: /tmp/bill.png]"], "home")
        self.say("-agent-jobs-vault-tidy", ["You are the nightly care."], "job")
        self.say("-workspace-secretword", ["Do not tell."], "closed")
        elsewhere = self.projects / "-srv-other/chat.jsonl"
        elsewhere.parent.mkdir(), elsewhere.write_text(self.chat.read_text().replace("lamp", "candle"))
        output(said.main, "--keep")
        kept = "".join(file.read_text() for file in (self.base / "state/said").glob("*.jsonl"))
        for wanted in ("Said beside the boat.", "this bill is wrong", "Sell the boat."):
            self.assertIn(wanted, kept)
        for unwanted in ("bill.png", "nightly care", "Do not tell", "candle"):
            self.assertNotIn(unwanted, kept)

    def test_a_chat_that_asks_is_shown_its_own_words(self):
        self.say("-workspace-boat", ["Said beside the boat."], "boat")
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "chat"}):
            text = output(said.main)[1]
        self.assertIn("please fix the lamp", text)
        self.assertNotIn("beside the boat", text)
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "unknown"}):
            self.assertIn("No session file of this chat", output(said.main)[1], "and never another's")

    def test_an_answer_given_twice_counts_twice_and_a_message_the_file_holds_twice_once(self):
        now = datetime.now(timezone.utc)
        ago = lambda minutes: (now - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")  # noqa: E731
        self.say("-workspace", [{"type": "user", "timestamp": ago(minutes), "message": {"content": "Yes, please."}} for minutes in (90, 30, 29.9)])
        self.assertEqual(output(said.main, "--only", "person")[1].count("Yes, please."), 2)

    def test_the_lines_that_give_a_secret_are_left_out(self):
        nothing = said.re.compile(r"(?!)")
        for text in ("someone@example.com hunter2x", "login: someone@example.com / hunter2x", "someone@example.com\n\nhunter2x", "Hunter2x", "the password is hunter2", "Passwort: hunter2", "pw hunter2", "PIN 4711", "password\nhunter2", "das Kennwort lautet hunter2", "api key = hunter2", "wifi passphrase:\n\nhunter2"):
            self.assertNotRegex(said.without_secrets(text, nothing), "(?i)hunter2|4711", text)
        for text in ("Password: Winter2026\nNow merge it, please.", "reset password?\n\nNow merge it, please.", "PIN 4711\nNow merge it, please."):
            self.assertEqual(said.without_secrets(text, nothing).split("\n")[::len(text.split("\n")) - 1], ["(a line about a secret, left out)", "Now merge it, please."])
        for text in ("Pin 3 notes at the top", "someone@example.com please", "write to someone@example.com before 10:30", "someone@example.com\nis his address since 2025", "0a1b2c3d4e5f", "I forgot my password again", "The page asks for a password.", "Use fewer tokens please", "we need a pin board"):
            self.assertEqual(said.without_secrets(text, nothing), text)

    def test_a_long_line_of_signs_does_not_hold_up_the_record(self):
        start = time.monotonic()
        for line in ("-" * 60_000, " " * 60_000 + "x", "pw " + "-" * 60_000, "@" * 60_000):
            said.without_secrets(line, said.re.compile(r"(?!)"))
        self.assertLess(time.monotonic() - start, 5)


if __name__ == "__main__":
    unittest.main()
