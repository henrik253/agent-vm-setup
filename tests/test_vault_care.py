"""tools/agent-vault/vault_care.py: the list of work for the nightly care of the memory, and the check of what the agent did."""

import gzip
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vault_care", ROOT / "tools/agent-vault/vault_care.py")
vault_care = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vault_care)
agent_vault = vault_care.load("agent_vault")

TODAY = date(2027, 1, 13)                  # a Wednesday


def note(summary="A note.", ask="", updated="2027-01-02", body="Text."):
    return f"---\nsummary: {summary}\n" + (f"ask: {ask}\n" if ask else "") + f"tags: [x]\nupdated: {updated}\n---\n\n{body}\n"


def read_whole(name, size, times=1, day="2027-01-12", vault="vault"):
    return [{"kind": "read", "vault": vault, "notes": [name], "whole": {name: size * 1024}, "why": "whole long note", "day": day, "words": ""}] * times


def missed(words, wanted, vault="vault"):
    return {"kind": "search", "vault": vault, "notes": [], "why": "missed", "words": words, "wanted": wanted, "wanted_in": vault, "day": "2027-01-12"}


def git(at, *args, mail="vm+agent@example.com", name="agent"):
    return subprocess.run(["git", "-C", str(at), "-c", f"user.name={name}", "-c", f"user.email={mail}", *args], capture_output=True, text=True, check=True).stdout


class Temporary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "vault"

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def on_github(self):
        """The vault as a repo with a copy on "GitHub", which is a folder here; returns that folder."""
        far = self.home / "far.git"
        git(self.home, "init", "-q", "--bare", "-b", "main", str(far))
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "vm"), git(self.root, "config", "user.email", "vm+agent@example.com")
        git(self.root, "add", "-A"), git(self.root, "commit", "-qm", "start", "--date=2027-01-01T12:00"), git(self.root, "remote", "add", "origin", str(far))
        git(self.root, "push", "-qu", "origin", "main")
        return far


class WorkTests(Temporary):
    def setUp(self):
        super().setUp()
        self.write("index.md", note(body="| when | note |\n|---|---|\n| boats | [[projects/boat]], [[sites/harbour]], [[notes/kept]] |"))
        self.write("projects/boat.md", note("How the boat is built.", body="We varnish the hull twice.\n" + "Planks and nails.\n" * 700))
        self.write("sites/harbour.md", note("The harbour's site.", body="The berth is booked by phone.\n" + "Rows of berths.\n" * 700))
        self.write("notes/kept.md", note(body="Long.\n" * 3000))
        self.write(".keep-as-is", "notes/kept.md\n")
        self.write(".closed-topics", "secretword\n")
        self.vault = agent_vault.Vault(self.root, today=lambda: TODAY, git=False, shared=self.home / "none")

    def work(self, *calls, tasks=None):
        return {kind: [key for key, _ in rows] for kind, rows in vault_care.work(self.vault, list(calls), "vault", tasks or {}, TODAY).items()}

    def test_a_long_note_is_split_only_when_that_pays_within_four_weeks(self):
        self.assertEqual(self.work(), {"state": [], "split": [], "words": [], "repair": []}, "long, but nobody reads it whole")
        self.assertEqual(self.work(*read_whole("projects/boat.md", 12.4, 8))["split"], [], "8 times 3.3 KB saved a week")
        self.assertEqual(self.work(*read_whole("projects/boat.md", 12.4, 9), *read_whole("sites/harbour.md", 20, 4))["split"], ["sites/harbour.md", "projects/boat.md"])
        self.assertEqual(self.work(*read_whole("projects/boat.md", 12.4, 30, day="2027-01-08"))["split"], [], "nobody reads it any more")
        self.assertEqual(self.work(*read_whole("notes/kept.md", 18, 30), *read_whole("projects/boat.md", 12.4, 30, vault="shared-vault"))["split"], [], "kept as it is, or in the other vault")

    def test_notes_in_work_and_the_persons_text_are_left_alone(self):
        self.on_github()
        long = [*read_whole("projects/boat.md", 20, 9), *read_whole("sites/harbour.md", 20, 9)]
        self.write("how-to/lone.md", "no header\n")
        git(self.root, "add", "-A"), git(self.root, "commit", "-qm", "lone")
        with unittest.mock.patch.object(vault_care, "in_work", return_value=(set(), set())):
            self.assertEqual(self.work(*long)["split"], ["projects/boat.md", "sites/harbour.md"])
            self.assertEqual(self.work()["repair"], ["no_header how-to/lone.md", "not_in_index how-to/lone.md"])
        self.assertEqual(self.work()["repair"], [], "committed a moment ago")
        self.write("sites/harbour.md", (self.root / "sites/harbour.md").read_text() + "His words.\n")
        git(self.root, "commit", "-qam", "his", mail="person@example.com")
        self.write("projects/boat.md", (self.root / "projects/boat.md").read_text() + "half a sent")
        now, persons = vault_care.in_work(self.vault)
        self.assertEqual((now >= {"projects/boat.md", "how-to/lone.md", "sites/harbour.md"}, persons), (True, {"sites/harbour.md"}))

    def test_a_missed_search_is_work_until_the_note_is_found_with_its_words(self):
        call = missed("lacquer for the outside", "projects/boat.md")
        self.assertEqual(self.work(call, call)["words"], ["lacquer for the outside > projects/boat.md"])
        self.assertEqual(self.work(missed("varnish the hull", "projects/boat.md"))["words"], [], "a search shows it by now")
        self.assertEqual(self.work(missed("secretword paint", "projects/boat.md"), missed("lacquer", "projects/gone.md"), missed("lacquer", "notes/kept.md"))["words"], [])
        self.vault.edit("projects/boat.md", add_ask="lacquer, paint the outside")
        self.assertEqual(self.work(call)["words"], [])

    def test_sentences_that_time_or_a_closed_task_has_overtaken_are_found(self):
        tasks = {"H7": {"status": "done", "closed": "2027-01-10", "how": "he said yes"}, "A3": {"status": "dropped", "closed": "", "how": ""}}
        old = ["- Waits for him: H7 the paint, H8 the sails.", "Blocked until A3 is there.", "We launch: planned for January 9.", "The berth is free until Monday.",
               "The mast is **not merged yet**.", "**Today, 10:00:** he is reminded.", "It runs since tonight.", "Next: the keel.", "Open until 2027-01-11."]
        fine = ["H7 the paint, decided.", "He asked for H7, done since January 10.", "On January 9 we launched.", "The show is planned for January 20.", '"wait for H7", he wrote.',
                "~~Waits for H7.~~", "Built on Monday.", "To be decided: the name.", "The fair is until February 2.", "We wait for H8.", "Not merged yet: secretword H7.", "Closes on March 3, 2026."]
        self.write("projects/sail.md", note(updated="2027-01-08", body="\n".join(old + fine)))
        found = vault_care.ran_out(self.vault, tasks, TODAY)
        self.assertEqual([row for _, _, row, _ in found], old)
        self.assertEqual((found[0][0], found[0][1]), ("projects/sail.md", 7))
        self.assertEqual(found[0][3], "H7 is done since 2027-01-10: he said yes")
        self.write("projects/sail.md", note(updated=TODAY.isoformat(), body="Next: the keel.\nIt runs since tonight.\nThe berth is free until Monday."))
        self.assertEqual(vault_care.ran_out(self.vault, tasks, TODAY), [], "written today")

    def test_what_was_judged_rests_for_a_month_and_a_night_has_a_limit(self):
        found = {"state": [], "split": [(f"n{i}.md", f"line {i}") for i in range(5)], "words": [], "repair": [("no_header a.md", "a.md has no header")]}
        keys = lambda listed: {kind: [key for key, _ in rows] for kind, rows in vault_care.tonight([found, found | {"split": []}], listed, TODAY).items()}
        self.assertEqual(keys({})["split"], ["split n0.md", "split n1.md", "split n2.md"])
        later = keys({"split n0.md": "2027-01-12", "split n1.md": "2026-12-15", "split n2.md": "2026-12-14", "repair no_header a.md": "2027-01-12"})
        self.assertEqual(later["split"], ["split n2.md", "split n3.md", "split n4.md"])
        self.assertEqual(later["repair"], [])

    def test_the_list_explains_only_the_kinds_it_has(self):
        nothing = {"state": [], "split": [], "words": [], "repair": []}
        self.assertEqual(vault_care.listing(nothing, [], []), "")
        text = vault_care.listing(nothing | {"repair": [("k", "a.md has no header")]}, [], [])
        self.assertTrue(text.startswith("## Repair"), text)
        self.assertIn("- a.md has no header", text)
        entries = [{"ts": "2027-01-12T10:00:00Z", "project": "boat", "summary": f"entry {i}"} for i in range(70)]
        text = vault_care.listing(nothing, entries, [{"id": "H7", "status": "done", "closed": "2027-01-10", "text": "Paint?", "how": "yes"}])
        self.assertIn("(10 older entries left out)", text)
        self.assertIn("boat: entry 69", text)
        self.assertNotIn("entry 9\n", text)
        self.assertIn("- H7 done 2027-01-10: Paint? — yes", text)
        self.assertNotIn("Doubtful lines:", text)
        tools = {tool["name"] for tool in agent_vault.TOOLS}
        job = next(job for job in json.loads((ROOT / "jobs/registry.json").read_text())["jobs"] if job["name"] == "vault-care")
        for used in set(__import__("re").findall(r"vault_[a-z]+", " ".join(vault_care.HOW.values()))):
            self.assertIn(used, tools)
            self.assertIn(used, job["calls"]["agent-vault"], "the list asks only for what the job may do")

    def test_claudes_own_memory_is_copied_and_comes_back_on_a_new_machine(self):
        home, projects = vault_care.home_folder(), self.home / "projects"
        for name, text in ((f"{home}-work/memory/MEMORY.md", "- [Boat](boat.md)\n"), (f"{home}-work/memory/boat.md", "He sails.\n"),
                           (f"{home}-work/memory/key.md", "token ghp_abcdefghijklmnopqrstuvwxyz\n"), (f"{home}-work/chat.jsonl", "{}")):
            (projects / name).parent.mkdir(parents=True, exist_ok=True)
            (projects / name).write_text(text)
        self.assertTrue(vault_care.copy_memory(self.vault, projects))
        self.assertEqual(vault_care.copy_memory(self.vault, projects), "", "nothing new, no commit")
        packed = (self.root / vault_care.MEMORY).read_bytes()
        self.assertEqual(json.loads(gzip.decompress(packed)), {"~-work/MEMORY.md": "- [Boat](boat.md)\n", "~-work/boat.md": "He sails.\n"})
        self.assertNotIn(b"sails", packed, "no search in the folder meets it")
        self.assertEqual(vault_care.restore_memory(self.vault, projects), 0, "there is a memory already")
        new = self.home / "new"
        self.assertEqual(vault_care.copy_memory(self.vault, new), "", "an empty machine does not empty the copy")
        self.assertEqual(vault_care.restore_memory(self.vault, new), 2)
        self.assertEqual((new / f"{home}-work/memory/boat.md").read_text(), "He sails.\n")
        (self.root / vault_care.MEMORY).write_bytes(gzip.compress(json.dumps({"../../x/evil.md": "x", "~-work/../evil.md": "x"}).encode()))
        self.assertEqual(vault_care.restore_memory(self.vault, self.home / "other"), 0)

    def test_both_sides_are_brought_together_without_an_agent(self):
        far = self.on_github()
        vault = agent_vault.Vault(self.root, today=lambda: TODAY, shared=self.home / "none")
        other = self.home / "other"
        git(self.home, "clone", "-q", str(far), str(other))
        (other / "notes/new.md").write_text("theirs\n")
        git(other, "add", "-A"), git(other, "commit", "-qm", "theirs"), git(other, "push", "-q")
        self.write("projects/boat.md", "changed")
        git(self.root, "commit", "-qam", "stayed here")
        self.assertEqual(vault.push(), [])
        self.assertIn("stayed here", git(far, "log", "--oneline"))
        self.assertEqual((self.root / "notes/new.md").read_text(), "theirs\n")
        git(other, "pull", "-q", "--rebase")
        (other / "projects/boat.md").write_text("theirs")
        git(other, "commit", "-qam", "theirs"), git(other, "push", "-q")
        self.write("projects/boat.md", "ours")
        git(self.root, "commit", "-qam", "ours")
        self.assertEqual([line.split(" ", 1)[1] for line in vault.push()], ["ours"], "two changes to one line: only somebody who reads both can join them")
        self.assertEqual(git(self.root, "status", "--porcelain"), "", "the folder is left as it was")


class NightTests(Temporary):
    """The job from the list to the worklog, as the runner calls it, with a database that only writes down what it is told."""

    def setUp(self):
        super().setUp()
        self.day = (date.today() - timedelta(days=5)).isoformat()
        self.write("index.md", note(body="[[projects/boat]]"))
        self.write("projects/boat.md", note("The boat.", updated=self.day, body="# Boat\n\nThe mast is not merged yet.\n\n" + "".join(f"Plank {n} is nailed to rib {n}.\n" for n in range(40))))
        self.far = self.on_github()
        (self.home / ".local/bin").mkdir(parents=True)
        database = self.home / ".local/bin/agent-db"
        database.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >>"$HOME/told.txt"\n[[ $1 != --eval ]] || cat "$HOME/news.json"\n')
        database.chmod(0o755)
        self.news(entries=0)
        self.env = {**os.environ, "HOME": str(self.home), "AGENT_VAULT": str(self.root), "AGENT_SHARED_VAULT": str(self.home / "none")}
        for name in ("GIT_AUTHOR_NAME", "AGENT_NAME"):
            self.env.pop(name, None)
        # the note was not written a moment ago
        past = {**self.env, "GIT_COMMITTER_DATE": f"{self.day}T12:00"}
        subprocess.run(["git", "-C", str(self.root), "commit", "-q", "--amend", "--no-edit", f"--date={self.day}T12:00"], env=past, check=True)
        git(self.root, "push", "-qf", "origin", "main")

    def news(self, entries, tasks=()):
        stamp = datetime.now(timezone.utc).isoformat()
        rows = [{"ts": stamp, "project": "boat", "summary": f"Merged mast {n}"} for n in range(entries)]
        (self.home / "news.json").write_text(json.dumps({"entries": rows, "tasks": list(tasks)}) + "\n")

    def care(self, *args, answer="", code=0):
        done = subprocess.run(["python3", "-I", str(ROOT / "tools/agent-vault/vault_care.py"), *args], env=self.env, input=answer, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout

    def agent(self, tool, name="vault-care", **arguments):
        done = subprocess.run(["python3", "-I", str(ROOT / "tools/agent-vault/agent_vault.py"), "call", tool, json.dumps(arguments)],
                              env={**self.env, "GIT_AUTHOR_NAME": name}, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)

    @staticmethod
    def answer(text="Corrected the mast in projects/boat.md.\n\nMore.", **more):
        return json.dumps({"type": "result", "is_error": False, "result": text, "total_cost_usd": .412, **more})

    def state(self):
        return json.loads((self.home / ".local/state/vault-care/state.json").read_text())

    def test_a_good_night(self):
        listed = self.care()
        self.assertIn('projects/boat.md:9: "The mast is not merged yet."', listed)
        self.assertNotIn("Split by topic", listed)
        self.agent("vault_edit", path="projects/boat.md", old="is not merged yet", new="is merged since January 9")
        said = self.care("--after", answer=self.answer())
        self.assertIn("1 notes of ~/vault changed (2 words out, 3 in); 0.41 units. Corrected the mast in projects/boat.md.", said)
        self.assertIn(f"done vault-care {said.splitlines()[0]}", (self.home / "told.txt").read_text())
        self.assertIn("More.", self.care("--last"))
        self.assertNotIn("run", self.state())
        self.assertEqual(git(self.root, "log", "-1", "--format=%an %ae").strip(), "vault-care vm+agent@example.com")
        self.assertIn("no care tonight", self.care(code=3))
        self.care("--after", answer=self.answer(), code=1)                     # no list is waiting

    def test_entries_are_worth_a_look_from_three_on_and_wait_until_then(self):
        self.care(), self.care("--after", answer=self.answer())                 # the doubtful line is judged
        self.news(entries=2)
        until = self.state()["until"]
        self.care(code=3)
        self.assertEqual(self.state()["until"], until)
        self.news(entries=2, tasks=[{"id": "H7", "status": "done", "closed": date.today().isoformat(), "text": "Paint?", "how": "yes"}])
        self.assertIn("Tasks that were closed", self.care())
        self.care("--after", answer=self.answer())
        self.assertGreater(self.state()["until"], until)

    def test_a_night_that_loses_text_is_taken_back_and_others_work_stays(self):
        self.care()
        before = (self.root / "projects/boat.md").read_text()
        planks = before[before.index("Plank 0"):].rstrip("\n")
        self.agent("vault_edit", path="projects/boat.md", old=planks, new="Planks.")
        self.agent("vault_write", name="codex", path="notes/sail.md", summary="Sails.", body="White.")
        self.assertIn("TAKEN BACK: 1 notes of ~/vault changed", self.care("--after", answer=self.answer(), code=1))
        self.assertEqual((self.root / "projects/boat.md").read_text(), before)
        self.assertTrue((self.root / "notes/sail.md").is_file())
        self.assertEqual(git(self.far, "rev-parse", "main"), git(self.root, "rev-parse", "HEAD"))
        self.assertNotIn("listed", self.state())

    def test_moved_text_is_not_lost_text(self):
        self.care()
        self.agent("vault_move", path="projects/boat.md", to="projects/boat-planks.md", start=11, lines=40, summary="The planks of the boat, one by one.", ask="planks, nails, ribs")
        self.assertIn("2 notes of ~/vault changed (0 words out, 0 in)", self.care("--after", answer=self.answer()))

    def test_an_agent_that_did_not_finish_gets_the_list_again(self):
        self.care()
        for answer in ("", "[]", self.answer(text="", subtype="error_max_budget_usd"), self.answer("You have reached your limit", is_error=True)):
            self.assertIn("The agent did not finish", self.care("--after", answer=answer, code=1))
            self.assertIn("The mast is not merged yet", self.care())

    def test_no_agent_starts_for_what_it_cannot_do(self):
        other = self.home / "other"
        git(self.home, "clone", "-q", str(self.far), str(other))
        (other / "projects/boat.md").write_text("theirs\n")
        git(other, "commit", "-qam", "theirs"), git(other, "push", "-q")
        self.write("projects/boat.md", "ours\n")
        git(self.root, "commit", "-qam", "ours")
        self.assertIn("GitHub does not take the commits", self.care(code=3))
        self.root.rename(self.home / "gone")
        self.assertIn("no vault yet", self.care(code=3))

    def test_a_look_remembers_nothing(self):
        self.assertIn("The mast", self.care("--look"))
        self.assertFalse((self.home / ".local/state/vault-care").exists())
        self.assertNotIn("claim", (self.home / "told.txt").read_text())
        self.care("--nonsense", code=1)

    def test_the_shared_vault_is_for_the_one_vm_that_claims_the_week(self):
        shared = self.home / "shared"
        (shared / "how-to").mkdir(parents=True)
        (shared / "how-to/paint.md").write_text(note(updated=self.day, body="The paint is not released yet."))
        self.env["AGENT_SHARED_VAULT"] = str(shared)
        self.assertIn("shared:how-to/paint.md:7", self.care())
        week = "shared-vault:care:{}-W{:02}".format(*date.today().isocalendar()[:2])
        self.assertIn(f"claim {week}", (self.home / "told.txt").read_text())
        database = self.home / ".local/bin/agent-db"
        database.write_text(database.read_text() + '[[ $1 != claim ]] || exit 3\n')
        self.assertNotIn("shared:how-to", self.care())


if __name__ == "__main__":
    unittest.main()
