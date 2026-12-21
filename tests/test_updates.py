import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import update_gate as gate
from scripts import update_host as host


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for module in (gate, host):
            p = patch.object(module, "ROOT", self.root)
            p.start()
            self.addCleanup(p.stop)

    def test_gate(self):
        s = {"active": {}}
        event = {"session_id": "abc", "hook_event_name": "UserPromptSubmit"}
        self.assertEqual(gate.hook(s, event), 0)
        s.update(pending="new", until=time.time() + 60)
        self.assertEqual(gate.hook(s, event), 2)
        self.assertIn("abc", s["active"])
        gate.hook(s, dict(event, hook_event_name="Stop"))
        self.assertFalse(s["active"])
        self.assertEqual(s["approved"]["abc"], "new")
        s["until"] = 0
        self.assertEqual(gate.hook(s, event), 0)

    def test_reject_bad_artifact(self):
        run = {
            "head_repository": {"full_name": host.REPO},
            "head_branch": "main",
            "event": "push",
            "conclusion": "success",
            "head_sha": "a" * 40,
            "id": 1,
            "run_number": 1,
        }
        artifact = {"id": 2, "name": "release", "expired": False, "digest": "invalid"}
        with (
            patch.object(
                host,
                "api",
                side_effect=[
                    json.dumps({"workflow_runs": [run]}),
                    json.dumps({"artifacts": [artifact]}),
                    b"bad",
                ],
            ),
            self.assertRaisesRegex(ValueError, "digest"),
        ):
            host.latest()
        self.assertFalse((self.root / run["head_sha"]).exists())

    def test_failed_check(self):
        with (
            patch.object(host, "latest", side_effect=ValueError("failed")),
            patch.object(host, "host") as deploy,
        ):
            host.tick()
            deploy.assert_not_called()

    def test_rollback(self):
        old = self.root / "old"
        old.mkdir()
        (self.root / "current").symlink_to(old)
        with (
            patch.object(host.subprocess, "run"),
            patch.object(host, "switch", side_effect=[RuntimeError(), None]) as switch,
        ):
            with self.assertRaises(RuntimeError):
                host.host(self.root / "candidate")
            switch.assert_called_with(old)

    def test_independent_and_pause(self):
        with (
            patch.object(
                host,
                "latest",
                side_effect=[("a", "test"), ("b", "next"), ("c", "last")],
            ),
            patch.object(host, "host", return_value="Installed") as deploy,
            patch.object(
                host,
                "vm",
                side_effect=[
                    "Waiting",
                    "Offline",
                    "Installed",
                    "Offline",
                    "Installed",
                    "Offline",
                ],
            ),
        ):
            host.tick()
            (self.root / "command-laptop").write_text("pause")
            host.tick()
            self.assertEqual(deploy.call_count, 1)
            (self.root / "command-laptop").write_text("retry")
            host.tick()
            data = json.loads((self.root / "status.json").read_text())
            self.assertEqual(data["machines"]["laptop"]["installed"], "c")
            self.assertEqual(data["machines"]["agent-vm2"]["status"], "Offline")

    def test_hook_merge(self):
        with patch.object(Path, "home", return_value=self.root):
            gate.install()
            gate.install()
            hooks = json.loads((self.root / ".claude/settings.json").read_text())[
                "hooks"
            ]
            self.assertEqual(len(hooks["Stop"]), 1)
