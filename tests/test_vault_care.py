"""tools/agent-vault/vault_care.py: the list of work for the nightly care of the memory, on a vault in a temporary folder."""

import importlib.util
import json
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vault_care", ROOT / "tools/agent-vault/vault_care.py")
vault_care = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vault_care)
agent_vault = vault_care.load("agent_vault")

TODAY = date(2027, 1, 13)


def note(summary="A note.", ask="", updated="2027-01-02", body="Text."):
    return f"---\nsummary: {summary}\n" + (f"ask: {ask}\n" if ask else "") + f"tags: [x]\nupdated: {updated}\n---\n\n{body}\n"


def read_whole(name, waste, vault="vault"):
    return {"kind": "read", "vault": vault, "notes": [name], "why": "whole long note", "waste": waste, "words": ""}


def missed(words, wanted, vault="vault"):
    return {"kind": "search", "vault": vault, "notes": [], "why": "missed", "waste": .1, "words": words, "wanted": wanted, "wanted_in": vault}


class CareTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()) / "vault"
        self.write("index.md", note(body="| when | note |\n|---|---|\n| boats | [[projects/boat]], [[sites/harbour]], [[notes/kept]], [[notes/new]] |"))
        self.write("projects/boat.md", note("How the boat is built.", body="We varnish the hull twice.\n" + "Planks and nails.\n" * 700))
        self.write("sites/harbour.md", note("The harbour's site.", body="The berth is booked by phone.\n" + "Rows of berths.\n" * 700))
        self.write("notes/kept.md", note(body="Long.\n" * 3000))
        self.write("notes/new.md", note(updated=TODAY.isoformat(), body="Long.\n" * 3000))
        self.write(".keep-as-is", "notes/kept.md\n")
        self.write(".closed-topics", "secretword\n")
        self.vault = agent_vault.Vault(self.root, today=lambda: TODAY, git=False, shared=self.root.parent / "none")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def work(self, *calls):
        return {kind: [key for key, _ in rows] for kind, rows in vault_care.work(self.vault, list(calls), "vault", TODAY).items()}

    def test_a_long_note_is_work_only_when_reading_it_whole_costs_enough(self):
        self.assertEqual(self.work(), {"split": [], "words": [], "repair": []}, "long, but nobody reads it whole")
        self.assertEqual(self.work(read_whole("projects/boat.md", .1))["split"], [])
        self.assertEqual(self.work(read_whole("projects/boat.md", .2), read_whole("sites/harbour.md", .9), read_whole("projects/boat.md", .2))["split"],
                         ["sites/harbour.md", "projects/boat.md"], "the costliest first")
        self.assertEqual(self.work(read_whole("notes/kept.md", 5), read_whole("notes/new.md", 5), read_whole("projects/boat.md", 5, "shared-vault"))["split"], [],
                         "kept as it is, changed today, or in the other vault")

    def test_a_missed_search_is_work_until_the_note_is_found_with_its_words(self):
        call = missed("lacquer for the outside", "projects/boat.md")
        self.assertEqual(self.work(call, call)["words"], ["lacquer for the outside > projects/boat.md"])
        self.assertEqual(self.work(missed("varnish the hull", "projects/boat.md"))["words"], [], "a search shows it by now")
        self.assertEqual(self.work(missed("secretword paint", "projects/boat.md"), missed("lacquer", "projects/gone.md"), missed("lacquer", "notes/kept.md"))["words"], [])
        self.vault.edit("projects/boat.md", add_ask="lacquer, paint the outside")
        self.assertEqual(self.work(call)["words"], [])

    def test_repairs_leave_out_what_was_written_today(self):
        self.write("how-to/lone.md", "no header, and it links [[nowhere]]\n")
        self.write("how-to/today.md", note(updated=TODAY.isoformat(), body="[[nowhere-else]]"))
        found = self.work()["repair"]
        self.assertEqual(found, ["broken_links how-to/lone.md: [[nowhere]]", "no_header how-to/lone.md", "not_in_index how-to/lone.md"])

    def test_claudes_own_memory_is_copied_and_comes_back_on_a_new_machine(self):
        home, projects = vault_care.home_folder(), self.root.parent / "projects"
        for name, text in ((f"{home}-work/memory/MEMORY.md", "- [Boat](boat.md)\n"), (f"{home}-work/memory/boat.md", "He sails.\n"),
                           (f"{home}-work/memory/key.md", "token ghp_abcdefghijklmnopqrstuvwxyz\n"), (f"{home}-work/chat.jsonl", "{}")):
            (projects / name).parent.mkdir(parents=True, exist_ok=True)
            (projects / name).write_text(text)
        self.assertTrue(vault_care.copy_memory(self.vault, projects))
        self.assertEqual(vault_care.copy_memory(self.vault, projects), "", "nothing new, no commit")
        self.assertEqual(json.loads((self.root / vault_care.MEMORY).read_text()), {"~-work/MEMORY.md": "- [Boat](boat.md)\n", "~-work/boat.md": "He sails.\n"})
        self.assertEqual(self.vault.find("sails", shared=False), [], "a copy is no note")
        self.assertEqual(vault_care.restore_memory(self.vault, projects), 0, "there is a memory already")
        new = self.root.parent / "new"
        self.assertEqual(vault_care.copy_memory(self.vault, new), "", "an empty machine does not empty the copy")
        self.assertEqual(vault_care.restore_memory(self.vault, new), 2)
        self.assertEqual((new / f"{home}-work/memory/boat.md").read_text(), "He sails.\n")
        (self.root / vault_care.MEMORY).write_text(json.dumps({"../../x/evil.md": "x", "~-work/../evil.md": "x"}))
        self.assertEqual(vault_care.restore_memory(self.vault, self.root.parent / "other"), 0)

    def test_what_was_listed_rests_for_a_week_and_a_night_has_a_limit(self):
        found = {"split": [(f"n{i}.md", f"line {i}") for i in range(5)], "words": [], "repair": [("no_header a.md", "a.md has no header")]}
        tonight = vault_care.rested(found, {}, TODAY)
        self.assertEqual([key for key, _ in tonight["split"]], ["n0.md", "n1.md", "n2.md"])
        listed = {"split n0.md": "2027-01-12", "split n1.md": "2027-01-12", "split n2.md": "2027-01-05", "repair no_header a.md": "2027-01-12"}
        later = vault_care.rested(found, listed, TODAY)
        self.assertEqual([key for key, _ in later["split"]], ["n2.md", "n3.md", "n4.md"])
        self.assertEqual(later["repair"], [])

    def test_the_list_says_nothing_when_there_is_nothing(self):
        self.assertEqual(vault_care.text({"split": [], "words": [], "repair": []}), "")
        self.assertIn("- a.md has no header", vault_care.text({"split": [], "words": [], "repair": [("k", "a.md has no header")]}))

    def test_commits_that_stayed_here_are_pushed_without_an_agent(self):
        def git(*args, at=self.root):
            return subprocess.run(["git", "-C", str(at), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                                  capture_output=True, text=True, check=True).stdout
        far = self.root.parent / "far.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(far)], check=True)
        git("init", "-q", "-b", "main")
        git("config", "user.name", "t"), git("config", "user.email", "t@example.com")
        git("add", "-A"), git("commit", "-qm", "start"), git("remote", "add", "origin", str(far)), git("push", "-qu", "origin", "main")
        vault = agent_vault.Vault(self.root, today=lambda: TODAY, shared=self.root.parent / "none")
        self.assertEqual(vault.push(), [])
        self.write("notes/kept.md", "changed")
        git("commit", "-qam", "stayed here")
        self.assertEqual(vault.push(), [])
        self.assertIn("stayed here", git("log", "--oneline", at=far))
        other = self.root.parent / "other"
        subprocess.run(["git", "clone", "-q", str(far), str(other)], check=True)
        (other / "notes/kept.md").write_text("theirs")
        git("commit", "-qam", "theirs", at=other), git("push", "-q", at=other)
        self.write("notes/kept.md", "ours")
        git("commit", "-qam", "ours")
        self.assertEqual([line.split(" ", 1)[1] for line in vault.push()], ["ours"], "two changes to one line: only somebody who reads both can join them")
        self.assertEqual(git("status", "--porcelain"), "", "the folder is left as it was")


if __name__ == "__main__":
    unittest.main()
