"""Tests for the monitor server (monitor/server/agent_monitor).

The login, the settings, the status estimate and the time buckets are plain Python and
run with any python3. The tests of the HTTP side need the server's own packages; they
are skipped without them. To run everything:

    monitor/server/.venv/bin/python -m unittest tests.test_monitor_server
"""

import asyncio
import base64
import hashlib
import json
import logging
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "monitor" / "server"))

from agent_monitor import auth, config, machines, status, usage  # noqa: E402

try:
    from agent_monitor.app import create_app
except ImportError:  # fastapi is not installed for this interpreter
    create_app = None

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)


def ago(seconds: float) -> datetime:
    return NOW - timedelta(seconds=seconds)


def quick_hash(password: str) -> str:
    """A password hash in the server's format, with a work factor fit for tests."""
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16, r=8, p=1, dklen=32)
    encode = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()  # noqa: E731
    return f"scrypt$16$8$1${encode(salt)}${encode(digest)}"


class PasswordTests(unittest.TestCase):
    def test_a_password_matches_its_own_hash_only(self):
        stored = auth.hash_password("correct horse battery")
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn("correct horse", stored)
        self.assertTrue(auth.verify_password("correct horse battery", stored))
        self.assertFalse(auth.verify_password("correct horse batterx", stored))

    def test_two_hashes_of_one_password_differ(self):
        self.assertNotEqual(auth.hash_password("same password"), auth.hash_password("same password"))

    def test_a_broken_stored_hash_matches_nothing(self):
        for stored in ("", "plain", "scrypt$x$8$1$AAAA$AAAA", "bcrypt$16$8$1$AAAA$AAAA", "scrypt$16$8$1$AAAA"):
            self.assertFalse(auth.verify_password("anything", stored), stored)


class SessionTests(unittest.TestCase):
    SECRET = "s" * 40
    HASH = "scrypt$16$8$1$c2FsdA$aGFzaA"

    def test_a_fresh_session_is_accepted(self):
        cookie = auth.make_session(self.SECRET, self.HASH, now=1000)
        self.assertTrue(auth.check_session(self.SECRET, self.HASH, cookie, now=1001))

    def test_a_session_ends_after_thirty_days(self):
        cookie = auth.make_session(self.SECRET, self.HASH, now=1000)
        self.assertTrue(auth.check_session(self.SECRET, self.HASH, cookie, now=1000 + auth.SESSION_SECONDS - 1))
        self.assertFalse(auth.check_session(self.SECRET, self.HASH, cookie, now=1000 + auth.SESSION_SECONDS + 1))

    def test_a_new_password_ends_every_session(self):
        cookie = auth.make_session(self.SECRET, self.HASH, now=1000)
        self.assertFalse(auth.check_session(self.SECRET, self.HASH + "x", cookie, now=1001))

    def test_another_secret_does_not_accept_the_session(self):
        cookie = auth.make_session(self.SECRET, self.HASH, now=1000)
        self.assertFalse(auth.check_session("t" * 40, self.HASH, cookie, now=1001))

    def test_a_changed_cookie_is_refused(self):
        cookie = auth.make_session(self.SECRET, self.HASH, now=1000)
        payload, signature = cookie.split(".")
        later = base64.urlsafe_b64encode(json.dumps({"exp": 10 ** 12, "v": 1}).encode()).rstrip(b"=").decode()
        for forged in (f"{later}.{signature}", f"{payload}.{signature[:-2]}AA", payload, "", None, "a.b.c", "!!.??"):
            self.assertFalse(auth.check_session(self.SECRET, self.HASH, forged, now=1001), forged)


class LimiterTests(unittest.TestCase):
    def test_five_wrong_attempts_lock_an_address_for_a_while(self):
        limiter = auth.LoginLimiter(attempts=5, window=300)
        for second in range(5):
            self.assertEqual(limiter.retry_after("10.0.0.7", now=second), 0)
            limiter.failed("10.0.0.7", now=second)
        self.assertGreater(limiter.retry_after("10.0.0.7", now=6), 0)
        self.assertEqual(limiter.retry_after("10.0.0.8", now=6), 0)       # others are not affected
        self.assertEqual(limiter.retry_after("10.0.0.7", now=400), 0)     # and it passes

    def test_a_right_password_clears_the_count(self):
        limiter = auth.LoginLimiter(attempts=2, window=300)
        limiter.failed("a", now=1)
        limiter.succeeded("a")
        limiter.failed("a", now=2)
        self.assertEqual(limiter.retry_after("a", now=3), 0)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.file = Path(self.dir.name) / "monitor.env"

    def write(self, text: str) -> None:
        self.file.write_text(text)

    def base(self) -> str:
        return ("MONITOR_DB_URI=mongodb://monitor:pw@127.0.0.1:27017/?authSource=admin\n"
                "MONITOR_PASSWORD_HASH='scrypt$16$8$1$c2FsdA$aGFzaA'\n"
                f"MONITOR_SESSION_SECRET={'k' * 64}\n")

    def test_the_file_is_read_and_the_defaults_fill_the_rest(self):
        self.write("# written by setup-host-monitor.sh\n\n" + self.base())
        settings = config.Settings.load(environ={}, env_file=self.file)
        self.assertEqual(settings.password_hash, "scrypt$16$8$1$c2FsdA$aGFzaA")   # quotes are taken off
        self.assertEqual((settings.bind, settings.port, settings.retention_days), ("0.0.0.0", 8080, 30))
        self.assertEqual(settings.libvirt_uri, "qemu:///system")
        self.assertEqual(settings.blocked_networks, [])

    def test_the_environment_wins_over_the_file(self):
        self.write(self.base() + "MONITOR_PORT=8080\n")
        settings = config.Settings.load(environ={"MONITOR_PORT": "9090", "OTHER": "ignored"}, env_file=self.file)
        self.assertEqual(settings.port, 9090)

    def test_networks_and_domains_are_parsed(self):
        self.write(self.base() + "MONITOR_BLOCKED_NETS=192.168.122.0/24, fd00::/64\nMONITOR_VM_DOMAINS=agent-vm1=ubuntu26.04\n")
        settings = config.Settings.load(environ={}, env_file=self.file)
        self.assertEqual([str(network) for network in settings.blocked_networks], ["192.168.122.0/24", "fd00::/64"])
        self.assertEqual(settings.vm_domains, {"agent-vm1": "ubuntu26.04"})

    def test_what_is_missing_or_wrong_is_named(self):
        cases = {
            "": "MONITOR_SESSION_SECRET",
            self.base().replace("k" * 64, "short"): "too short",
            self.base() + "MONITOR_PORT=eighty\n": "MONITOR_PORT",
            self.base() + "MONITOR_PORT=70000\n": "MONITOR_PORT",
            self.base() + "MONITOR_BLOCKED_NETS=not-a-network\n": "MONITOR_BLOCKED_NETS",
            self.base() + "MONITOR_VM_DOMAINS=agent-vm1\n": "MONITOR_VM_DOMAINS",
        }
        for text, expected in cases.items():
            self.write(text)
            with self.assertRaises(config.ConfigError) as raised:
                config.Settings.load(environ={}, env_file=self.file)
            self.assertIn(expected, str(raised.exception))

    def test_an_error_never_repeats_a_secret(self):
        self.write(self.base().replace("k" * 64, "tooshortsecret"))
        with self.assertRaises(config.ConfigError) as raised:
            config.Settings.load(environ={}, env_file=self.file)
        self.assertNotIn("tooshortsecret", str(raised.exception))


class BlockedNetworkTests(unittest.TestCase):
    NETS = config.parse_networks("192.168.122.0/24 fd00:122::/64")

    def test_the_vm_bridge_is_refused_and_the_rest_is_not(self):
        for address in ("192.168.122.1", "192.168.122.57", "::ffff:192.168.122.57", "fd00:122::5", "fd00:122::5%virbr0"):
            self.assertTrue(config.is_blocked(address, self.NETS), address)
        for address in ("192.168.1.20", "127.0.0.1", "100.101.102.103", "::1", "192.168.123.1"):
            self.assertFalse(config.is_blocked(address, self.NETS), address)

    def test_an_unreadable_address_is_refused_while_a_block_list_is_set(self):
        self.assertTrue(config.is_blocked("not-an-address", self.NETS))
        self.assertFalse(config.is_blocked("not-an-address", []))
        self.assertFalse(config.is_blocked(None, self.NETS))


class StatusTests(unittest.TestCase):
    def state(self, session: dict, alive: "bool | None" = True, online: bool = True) -> dict:
        return status.session_status(session, NOW, alive, online)

    def test_an_open_turn_with_recent_steps_is_working(self):
        result = self.state({"turn_open": True, "last_event_at": ago(5)})
        self.assertEqual((result["state"], result["label"]), ("working", "working"))

    def test_a_tool_call_names_its_tool(self):
        session = {"turn_open": True, "last_event_at": ago(5), "pending_tool": {"name": "Bash", "since": ago(5)}}
        result = self.state(session)
        self.assertEqual((result["state"], result["label"], result["since"]), ("working", "running Bash", ago(5)))

    def test_a_tool_call_without_result_for_a_minute_is_blocked(self):
        session = {"turn_open": True, "last_event_at": ago(90), "pending_tool": {"name": "Bash", "since": ago(90)}}
        result = self.state(session)
        self.assertEqual(result["state"], "blocked")
        self.assertIn("approval", result["label"])
        self.assertEqual(result["since"], ago(90))

    def test_a_question_to_the_person_is_waiting_at_once(self):
        for name in ("AskUserQuestion", "ExitPlanMode", "request_user_input_async"):
            session = {"turn_open": True, "last_event_at": ago(2), "pending_tool": {"name": name, "since": ago(2)}}
            self.assertEqual(self.state(session)["state"], "waiting", name)

    def test_an_open_turn_that_went_silent_is_quiet(self):
        self.assertEqual(self.state({"turn_open": True, "last_event_at": ago(600)})["state"], "quiet")

    def test_a_closed_turn_waits_for_the_person_while_the_process_runs(self):
        result = self.state({"turn_open": False, "last_event_at": ago(600)})
        self.assertEqual((result["state"], result["label"]), ("waiting", "waiting for you"))

    def test_without_a_process_the_session_has_ended(self):
        for session in ({"turn_open": False, "last_event_at": ago(600)}, {"turn_open": True, "last_event_at": ago(5)}):
            self.assertEqual(self.state(session, alive=False)["state"], "ended")

    def test_without_a_process_list_time_decides(self):
        recent = {"turn_open": False, "last_event_at": ago(3600)}
        old = {"turn_open": False, "last_event_at": ago(13 * 3600)}
        old_open = {"turn_open": True, "last_event_at": ago(13 * 3600)}
        self.assertEqual(self.state(recent, alive=None)["state"], "waiting")
        self.assertEqual(self.state(old, alive=None)["state"], "ended")
        self.assertEqual(self.state(old_open, alive=None)["state"], "ended")

    def test_an_offline_vm_says_nothing_current(self):
        result = self.state({"turn_open": True, "last_event_at": ago(5)}, online=False)
        self.assertEqual(result["state"], "offline")

    def test_a_vm_is_online_while_its_collector_reports(self):
        self.assertTrue(status.vm_online({"seen_at": ago(20)}, NOW))
        self.assertFalse(status.vm_online({"seen_at": ago(120)}, NOW))
        self.assertFalse(status.vm_online({}, NOW))
        self.assertFalse(status.vm_online(None, NOW))


class MachineTests(unittest.TestCase):
    STATS = ("Domain: 'vm1'\n  state.state=1\n  state.reason=1\n  balloon.current=1048576\n  balloon.maximum=2621440\n"
             "  vcpu.current=2\n  vcpu.0.state=1\n  vcpu.0.halted=no\n\nDomain: 'spare'\n  state.state=5\n  vcpu.current=4\n")

    def test_the_vms_are_read_from_virsh(self):
        self.assertEqual(machines.parse_domstats(self.STATS), {
            "vm1": {"state": "running", "cpus": 2, "memory_mb": 2560},
            "spare": {"state": "off", "cpus": 4, "memory_mb": None}})
        self.assertEqual(machines.parse_domstats(""), {})

    def test_each_vm_is_placed_on_its_machine(self):
        placed = {vm["vm"]: vm for vm in machines.place(
            ["agent-vm1", "server"], machines.parse_domstats(self.STATS), {"agent-vm1": "vm1"})}
        self.assertEqual({name: (vm["on"], vm["reports"]) for name, vm in placed.items()},
                         {"agent-vm1": ("host", True), "spare": ("host", False), "server": ("separate", True)})
        self.assertEqual((placed["agent-vm1"]["domain"], placed["agent-vm1"]["cpus"]), ("vm1", 2))

    def test_without_libvirt_only_the_configured_vms_are_placed(self):
        placed = machines.place(["agent-vm1", "other"], None, {"agent-vm1": "vm1"})
        self.assertEqual([(vm["vm"], vm["on"]) for vm in placed], [("agent-vm1", "host"), ("other", "unknown")])

    def test_a_host_that_tells_nothing_still_has_a_name(self):
        with tempfile.TemporaryDirectory() as empty:
            facts = machines.host_facts(Path(empty))
        self.assertTrue(facts["name"])
        self.assertEqual((facts["model"], facts["load"], facts["laptop"]), (None, None, False))

    def test_the_host_is_described_by_its_own_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path, text in {"etc/os-release": 'PRETTY_NAME="Ubuntu 26.04 LTS"\n', "proc/loadavg": "0.50 0.40 0.30 1/2 3\n",
                               "proc/meminfo": "MemTotal: 2048 kB\nMemAvailable: 1024 kB\n",
                               "sys/class/dmi/id/product_name": "20KN", "sys/class/dmi/id/product_version": "ThinkPad E480",
                               "sys/class/power_supply/BAT0/type": "Battery"}.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            facts = machines.host_facts(root)
        self.assertEqual((facts["model"], facts["os"], facts["load"], facts["laptop"]),
                         ("ThinkPad E480", "Ubuntu 26.04 LTS", [0.5, 0.4, 0.3], True))
        self.assertEqual(facts["mem"], {"total_mb": 2, "available_mb": 1})


class AliveTests(unittest.TestCase):
    def session(self, sid, agent="claude-code", cwd="/work/a", seconds=10, parent=None):
        return {"_id": sid, "agent": agent, "cwd": cwd, "last_event_at": ago(seconds), "parent": parent}

    def test_a_process_keeps_the_session_of_its_directory_alive(self):
        sessions = [self.session("old", seconds=900), self.session("new", seconds=10), self.session("other", cwd="/work/b")]
        alive = status.alive_sessions(sessions, [{"agent": "claude-code", "cwd": "/work/a"}])
        self.assertEqual(alive, {"new": True, "old": False, "other": False})

    def test_two_processes_in_one_directory_keep_two_sessions(self):
        sessions = [self.session("a", seconds=10), self.session("b", seconds=20), self.session("c", seconds=30)]
        procs = [{"agent": "claude-code", "cwd": "/work/a"}] * 2
        self.assertEqual(status.alive_sessions(sessions, procs), {"a": True, "b": True, "c": False})

    def test_a_process_that_changed_directory_keeps_the_most_recent_session(self):
        sessions = [self.session("recent", seconds=10), self.session("older", seconds=500)]
        alive = status.alive_sessions(sessions, [{"agent": "claude-code", "cwd": "/somewhere/else"}])
        self.assertEqual(alive, {"recent": True, "older": False})

    def test_agents_are_kept_apart(self):
        sessions = [self.session("claude"), self.session("codex", agent="codex")]
        alive = status.alive_sessions(sessions, [{"agent": "codex", "cwd": "/work/a"}])
        self.assertEqual(alive, {"claude": False, "codex": True})

    def test_a_subagent_lives_as_long_as_its_parent(self):
        sessions = [self.session("main"), self.session("sub", parent="main"), self.session("gone", cwd="/x"),
                    self.session("orphan", parent="gone")]
        alive = status.alive_sessions(sessions, [{"agent": "claude-code", "cwd": "/work/a"}])
        self.assertEqual(alive, {"main": True, "sub": True, "gone": False, "orphan": False})

    def test_no_process_list_means_unknown_not_ended(self):
        self.assertEqual(status.alive_sessions([self.session("a")], None), {"a": None})
        self.assertEqual(status.alive_sessions([self.session("a")], []), {"a": False})


class BucketTests(unittest.TestCase):
    BERLIN = usage.zone("Europe/Berlin")

    def test_the_bucket_follows_the_range(self):
        cases = {1: "1m", 6: "5m", 24: "15m", 7 * 24: "1d", 30 * 24: "1d", 100: "1h"}
        for hours, expected in cases.items():
            self.assertEqual(usage.auto_bucket(NOW - timedelta(hours=hours), NOW), expected, hours)

    def test_buckets_start_on_round_local_times(self):
        moment = datetime(2026, 12, 16, 10, 37, 41, tzinfo=UTC)          # 11:37 in Berlin
        self.assertEqual(usage.floor_bucket(moment, "15m", self.BERLIN), datetime(2026, 12, 16, 10, 30, tzinfo=UTC))
        self.assertEqual(usage.floor_bucket(moment, "1h", self.BERLIN), datetime(2026, 12, 16, 10, 0, tzinfo=UTC))
        self.assertEqual(usage.floor_bucket(moment, "1d", self.BERLIN), datetime(2026, 12, 15, 23, 0, tzinfo=UTC))

    def test_every_bucket_of_the_range_is_listed(self):
        start, end = datetime(2026, 12, 16, 10, 7, tzinfo=UTC), datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
        starts = usage.bucket_starts(start, end, "15m", self.BERLIN)
        self.assertEqual([moment.strftime("%H:%M") for moment in starts], ["10:00", "10:15", "10:30", "10:45"])

    def test_days_follow_the_local_calendar_when_the_clocks_change(self):
        # In Berlin the night of 2026-03-29 has 23 hours.
        start, end = datetime(2026, 3, 27, 12, tzinfo=UTC), datetime(2026, 3, 31, 12, tzinfo=UTC)
        starts = usage.bucket_starts(start, end, "1d", self.BERLIN)
        self.assertEqual([moment.astimezone(self.BERLIN).hour for moment in starts], [0] * 5)
        lengths = [(b - a).total_seconds() / 3600 for a, b in zip(starts, starts[1:])]
        self.assertEqual(lengths, [24, 24, 23, 24])

    def test_a_range_too_fine_for_a_chart_is_refused(self):
        with self.assertRaises(usage.UsageError):
            usage.bucket_starts(NOW - timedelta(days=30), NOW, "1m", self.BERLIN)
        with self.assertRaises(usage.UsageError):
            usage.bucket_starts(NOW, NOW - timedelta(hours=1), "1h", self.BERLIN)
        with self.assertRaises(usage.UsageError):
            usage.bucket_starts(NOW - timedelta(hours=1), NOW, "2h", self.BERLIN)

    def test_an_unknown_time_zone_falls_back_to_utc(self):
        self.assertEqual(usage.zone("Mars/Olympus").key, "UTC")
        self.assertEqual(usage.zone("").key, "UTC")

    def test_the_query_names_only_known_buckets_and_groups(self):
        stages = usage.pipeline(ago(3600), NOW, "5m", "agent", "Europe/Berlin", {"vm": "agent-vm1"})
        self.assertEqual(stages[0]["$match"], {"ts": {"$gte": ago(3600), "$lt": NOW}, "vm": "agent-vm1"})
        truncation = stages[1]["$group"]["_id"]["t"]["$dateTrunc"]
        self.assertEqual((truncation["unit"], truncation["binSize"], truncation["timezone"]), ("minute", 5, "Europe/Berlin"))
        for bucket, group in (("5m", "$where"), ("7m", "agent")):
            with self.assertRaises(usage.UsageError):
                usage.pipeline(ago(3600), NOW, bucket, group, "UTC")


class ShapeTests(unittest.TestCase):
    STARTS = [datetime(2026, 12, 16, 10, minute, tzinfo=UTC) for minute in (0, 15, 30)]

    def row(self, start, key, **tokens):
        return {"_id": {"t": start, "k": key}, "requests": 1, **tokens}

    def test_empty_buckets_stay_in_the_chart(self):
        rows = [self.row(self.STARTS[0], "codex", output=10), self.row(self.STARTS[2], "codex", output=5, input=1)]
        shaped = usage.shape(rows, self.STARTS, "agent")
        self.assertEqual([point["t"] for point in shaped["points"]], self.STARTS)
        self.assertEqual(shaped["points"][1]["values"], {})
        self.assertEqual(shaped["points"][2]["values"]["codex"]["output"], 5)
        self.assertEqual(shaped["series"], [{"key": "codex", "input": 1, "output": 15, "cache_read": 0, "cache_write": 0,
                                             "reasoning": 0, "requests": 2}])

    def test_series_are_ordered_by_tokens_without_cache_reads(self):
        rows = [self.row(self.STARTS[0], "a", output=10, cache_read=10 ** 6), self.row(self.STARTS[0], "b", output=20)]
        self.assertEqual([series["key"] for series in usage.shape(rows, self.STARTS, "agent")["series"]], ["b", "a"])

    def test_a_time_without_zone_from_the_database_is_utc(self):
        rows = [self.row(self.STARTS[1].replace(tzinfo=None), "a", output=7)]
        self.assertEqual(usage.shape(rows, self.STARTS, "agent")["points"][1]["values"]["a"]["output"], 7)

    def test_without_grouping_there_is_one_series(self):
        rows = [{"_id": {"t": self.STARTS[0], "k": None}, "output": 3, "requests": 2}]
        shaped = usage.shape(rows, self.STARTS, "none")
        self.assertEqual([series["key"] for series in shaped["series"]], ["all"])

    def test_the_tail_of_many_series_becomes_other(self):
        rows = [self.row(self.STARTS[0], f"model-{index:02d}", output=100 - index) for index in range(usage.MAX_SERIES + 3)]
        shaped = usage.shape(rows, self.STARTS, "model")
        keys = [series["key"] for series in shaped["series"]]
        self.assertEqual(len(keys), usage.MAX_SERIES + 1)
        self.assertEqual(keys[-1], "other")
        # 100-12, 100-13 and 100-14 are the three smallest
        self.assertEqual(shaped["series"][-1]["output"], 88 + 87 + 86)
        self.assertEqual(shaped["points"][0]["values"]["other"]["output"], 88 + 87 + 86)
        self.assertEqual(sum(series["output"] for series in shaped["series"]), sum(100 - index for index in range(15)))


class ScreenTests(unittest.TestCase):
    """The JPEG quality the page asks for, and how often a VM is captured."""

    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed for this interpreter")
        from agent_monitor import screens
        self.screens = screens
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # A noisy picture, so that the JPEG quality changes its size.
        picture = Path(folder.name) / "screen.png"
        Image.effect_noise((640, 400), 64).convert("RGB").save(picture)
        self.calls = Path(folder.name) / "calls"
        fake = f"sh -c 'echo x >> {self.calls}; cp {picture} \"$1\"' sh {{out}}"
        self.shots = screens.Screens("qemu:///system", command=fake)

    def test_qualities_are_clamped_to_a_few_steps(self):
        allowed = self.screens.allowed_quality
        self.assertEqual([allowed(q) for q in (-5, 0, 21, 33, 80, 95, 100, 10_000)], [20, 20, 20, 35, 80, 95, 95, 95])

    def test_a_lower_quality_makes_a_smaller_picture_of_the_same_capture(self):
        async def run():
            return await self.shots.jpeg("vm1", 480, 90), await self.shots.jpeg("vm1", 480, 30)
        high, low = asyncio.run(run())
        self.assertLess(len(low), len(high))
        self.assertEqual(self.calls.read_text().count("x"), 1)  # both from one capture

    def test_a_vm_is_captured_at_most_twice_a_second(self):
        self.assertGreaterEqual(self.screens.CACHE_SECONDS, 0.5)


@unittest.skipIf(create_app is None, "needs the server's packages: run with monitor/server/.venv/bin/python")
class HttpTests(unittest.TestCase):
    """The parts of the HTTP side that need no database: who is let in, and the login."""

    PASSWORD = "a long test password"
    LAN = ("192.168.1.20", 50000)
    VM = ("192.168.122.57", 50000)
    LOCAL = ("127.0.0.1", 50000)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        web = Path(self.dir.name) / "dist"
        (web / "assets").mkdir(parents=True)
        (web / "index.html").write_text("<!doctype html><title>app</title>")
        (web / "assets" / "app.js").write_text("console.log(1)")
        (Path(self.dir.name) / "secret.txt").write_text("outside the web directory")
        self.settings = config.Settings(
            db_uri="mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=50", password_hash=quick_hash(self.PASSWORD),
            session_secret="k" * 64, blocked_networks=config.parse_networks("192.168.122.0/24"), web_dir=web)
        assert create_app is not None
        self.app = create_app(self.settings)
        logging.getLogger("agent_monitor").setLevel(logging.ERROR)   # wrong passwords are meant here

    def call(self, method, path, client=LAN, headers=None, body=None):
        async def run():
            raw = json.dumps(body).encode() if body is not None else b""
            pairs = [(name.lower().encode(), value.encode()) for name, value in (headers or {}).items()]
            if body is not None:
                pairs.append((b"content-type", b"application/json"))
            scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
                     "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                     "headers": pairs, "client": client, "server": ("monitor", 8080)}
            sent, requested = [], []

            async def receive():
                if requested:
                    await asyncio.Event().wait()     # the client stays connected and sends no more
                requested.append(True)
                return {"type": "http.request", "body": raw, "more_body": False}

            async def send(message):
                sent.append(message)

            await self.app(scope, receive, send)
            headers_out = {name.decode().lower(): value.decode() for name, value in sent[0]["headers"]}
            return sent[0]["status"], headers_out, b"".join(message.get("body", b"") for message in sent[1:])

        return asyncio.run(run())

    def login(self, password=None, **kwargs):
        return self.call("POST", "/api/login", body={"password": password or self.PASSWORD}, **kwargs)

    def cookie(self, **kwargs) -> str:
        status_code, headers, _ = self.login(**kwargs)
        self.assertEqual(status_code, 200)
        return headers["set-cookie"]

    def test_a_vm_is_refused_everywhere(self):
        for path in ("/", "/assets/app.js", "/api/me", "/api/overview"):
            status_code, _, body = self.call("GET", path, client=self.VM)
            self.assertEqual(status_code, 403, path)
            self.assertNotIn(b"app", body)
        self.assertEqual(self.login(client=self.VM)[0], 403)

    def test_a_vm_cannot_pose_as_someone_else(self):
        status_code, _, _ = self.call("GET", "/api/me", client=self.VM, headers={"X-Forwarded-For": "192.168.1.20"})
        self.assertEqual(status_code, 403)

    def test_the_api_asks_for_the_login(self):
        for path in ("/api/overview", "/api/sessions", "/api/events", "/api/usage", "/api/worklog", "/api/claims", "/api/tools", "/api/jobs", "/api/machines",
                     "/api/stream", "/api/vms/agent-vm1/screen.jpg", "/api/anything"):
            status_code, _, body = self.call("GET", path)
            self.assertEqual((status_code, json.loads(body)), (401, {"error": "login required"}), path)

    def test_the_app_itself_and_the_login_state_are_open(self):
        self.assertEqual(self.call("GET", "/")[0], 200)
        status_code, _, body = self.call("GET", "/api/me")
        self.assertEqual((status_code, json.loads(body)["authenticated"]), (200, False))

    def test_the_right_password_gives_a_session(self):
        cookie = self.cookie()
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=lax", cookie)
        self.assertNotIn("Secure", cookie)            # plain HTTP on the LAN
        self.assertNotIn(self.PASSWORD, cookie)
        _, _, body = self.call("GET", "/api/me", headers={"Cookie": cookie.split(";")[0]})
        self.assertTrue(json.loads(body)["authenticated"])

    def test_over_tailscale_the_cookie_is_for_https_only(self):
        cookie = self.cookie(client=self.LOCAL, headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.9"})
        self.assertIn("Secure", cookie)
        # Only this machine's own proxy is believed; anyone else can write that header.
        self.assertNotIn("Secure", self.cookie(headers={"X-Forwarded-Proto": "https"}))

    def test_wrong_passwords_are_refused_and_then_slowed_down(self):
        for _ in range(5):
            status_code, _, body = self.login("not the password")
            self.assertEqual((status_code, json.loads(body)), (401, {"error": "wrong password"}))
        status_code, headers, body = self.login("not the password")
        self.assertEqual(status_code, 429)
        self.assertGreater(int(headers["retry-after"]), 0)
        self.assertEqual(self.login()[0], 429)                           # even the right one has to wait
        self.assertEqual(self.login(client=("192.168.1.21", 1))[0], 200)  # another device is not affected

    def test_attempts_through_tailscale_count_per_device(self):
        for _ in range(5):
            self.login("not the password", client=self.LOCAL, headers={"X-Forwarded-For": "100.64.0.9"})
        self.assertEqual(self.login(client=self.LOCAL, headers={"X-Forwarded-For": "100.64.0.9"})[0], 429)
        self.assertEqual(self.login(client=self.LOCAL, headers={"X-Forwarded-For": "100.64.0.10"})[0], 200)
        # From the LAN the header is the client's own claim and changes nothing.
        for _ in range(5):
            self.login("not the password", headers={"X-Forwarded-For": "1.2.3.4"})
        self.assertEqual(self.login(headers={"X-Forwarded-For": "5.6.7.8"})[0], 429)

    def test_a_login_without_a_password_is_a_bad_request(self):
        for body in ({}, {"password": ""}, {"password": 12345}, ["x"], {"password": "x" * 2000}):
            self.assertEqual(self.call("POST", "/api/login", body=body)[0], 400, body)

    def test_logging_out_takes_the_cookie_back(self):
        _, headers, _ = self.call("POST", "/api/logout")
        self.assertIn("agent_monitor=", headers["set-cookie"])
        self.assertIn("Max-Age=0", headers["set-cookie"])

    def test_every_answer_carries_the_security_headers(self):
        for path, client in (("/", self.LAN), ("/api/overview", self.LAN), ("/api/me", self.LAN), ("/", self.VM)):
            _, headers, _ = self.call("GET", path, client=client)
            self.assertEqual(headers.get("x-frame-options"), "DENY", path)
            self.assertEqual(headers.get("x-content-type-options"), "nosniff", path)
            self.assertIn("default-src 'self'", headers.get("content-security-policy", ""), path)

    def test_only_files_of_the_web_app_are_served(self):
        status_code, headers, body = self.call("GET", "/assets/app.js")
        self.assertEqual((status_code, body), (200, b"console.log(1)"))
        self.assertIn("immutable", headers["cache-control"])
        for path in ("/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt", "/sessions/some-id"):
            status_code, headers, body = self.call("GET", path)
            self.assertEqual(status_code, 200, path)
            self.assertIn(b"<title>app</title>", body, path)      # the app's own page, never the file
            self.assertEqual(headers["cache-control"], "no-cache", path)

    def test_without_a_built_web_app_the_page_says_so(self):
        self.settings.web_dir = Path(self.dir.name) / "missing"
        status_code, _, body = self.call("GET", "/")
        self.assertEqual(status_code, 503)
        self.assertIn(b"setup-host-monitor.sh", body)


if __name__ == "__main__":
    unittest.main()
