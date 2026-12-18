"""Tests for the monitor's installation scripts, with fake command-line tools.

scripts/enroll-vm-monitor.sh is fed to `bash -s` on stdin, exactly as the host does it
over SSH. Of setup-host-monitor.sh, the parts that need neither root nor Ubuntu are run
one function at a time: the settings file, the database login, --add-vm, --set-password.
What the script does with apt, systemd, ufw and Tailscale is not covered here.
"""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ENROLL = ROOT / "scripts/enroll-vm-monitor.sh"
HOST = ROOT / "setup-host-monitor.sh"
BASH = shutil.which("bash") or "/bin/bash"
DB_PASSWORD = "FAKE-DB-PASSWORD"
ADMIN_PASSWORD = "FAKE-ADMIN-PASSWORD"
DASHBOARD_PASSWORD = "fake dashboard password"

sys.path.insert(0, str(ROOT / "monitor" / "server"))
from agent_monitor import auth  # noqa: E402

# Every fake appends one JSON line per call to ~/calls.jsonl.
RECORD = '''#!/usr/bin/env python3
import json, os, pathlib, sys
home = pathlib.Path(os.environ["HOME"])
name = pathlib.Path(sys.argv[0]).name
def record(**more):
    with (home / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps({"tool": name, "args": sys.argv[1:], "cwd": os.getcwd(), **more}) + "\\n")
'''

FAKE_UV = RECORD + '''
record()
if os.environ.get("FAKE_UV_FAILS"):
    print("error: network unreachable", file=sys.stderr)
    sys.exit(2)
python = pathlib.Path(".venv/bin/python")
python.parent.mkdir(parents=True, exist_ok=True)
# Stands in for the environment's Python. It can be told to work only where it was built.
python.write_text('#!/bin/sh\\ncase "$FAKE_PYTHON_BREAKS_IN:$PWD" in ?*:*/collector) exit 1 ;; esac\\n')
python.chmod(0o755)
'''

FAKE_SYSTEMCTL = RECORD + '''
record()
if "is-active" in sys.argv and os.environ.get("FAKE_COLLECTOR_STOPS"):
    sys.exit(3)
'''

FAKE_LOGINCTL = RECORD + '''
record()
state = home / "linger"
if "show-user" in sys.argv:
    print("yes" if state.exists() else "no")
elif "enable-linger" in sys.argv:
    if os.environ.get("FAKE_LINGER_REFUSED"):
        sys.exit(1)
    state.write_text("yes")
'''

FAKE_QUIET = RECORD + '''
record()
if name == "journalctl":
    print("agent-collector: THE-LAST-MESSAGES")
'''

FAKE_MONGOSH = RECORD + '''
script = sys.argv[-1]
record(stdin=sys.stdin.read(), env={k: v for k, v in os.environ.items()
                                    if k in ("MONGO_ADMIN_PW", "VM", "ROLE", "MON_LOGIN", "MON_PW", "MON_DB", "MON_ROLE")})
if os.environ.get("FAKE_DB_DOWN"):
    sys.exit(1)
if "getUser(process.env.VM)" in script:
    print(os.environ.get("FAKE_VM_LOGIN", "yes"))
elif "seen_at" in script:
    # the first question is asked before the collector starts; later ones find a newer report
    counter = home / "seen"
    asked = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(asked + 1))
    print(1000 if asked < int(os.environ.get("FAKE_REPORTS_AFTER", "2")) else 2000)
else:
    print("1")
'''

FAKE_SSH = RECORD + '''
data = sys.stdin.buffer.read()
record(stdin_bytes=len(data), stdin_head=data[:2].hex(), stdin_text=data[:200].decode("utf-8", "replace"))
sys.exit(int(os.environ.get("FAKE_SSH_RC", "0")))
'''


class Sandbox(unittest.TestCase):
    """A temporary home with fake tools in front of the real ones."""

    fakes: dict = {}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for name, text in self.fakes.items():
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o700)
        self.env = {
            "HOME": str(self.home), "USER": "tester",
            "PATH": os.pathsep.join([str(bin_dir), str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
        }
        (self.home / ".config/agent-vm").mkdir(parents=True)

    def calls(self, tool=None):
        path = self.home / "calls.jsonl"
        found = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [call for call in found if tool is None or call["tool"] == tool]

    def run_script(self, *args, **extra_env):
        return subprocess.run([BASH, str(HOST), *args], cwd=ROOT, env={**self.env, **extra_env}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, check=False)

    def run_function(self, call, **extra_env):
        """One function of the script: everything but its last line (`main "$@"`), then the call."""
        return subprocess.run([BASH, "-c", f'eval "$(sed \'$d\' "{HOST}")"\n{call}'], cwd=ROOT, env={**self.env, **extra_env},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


class EnrollTests(Sandbox):
    fakes = {"uv": FAKE_UV, "systemctl": FAKE_SYSTEMCTL, "loginctl": FAKE_LOGINCTL, "journalctl": FAKE_QUIET,
             "gsettings": FAKE_QUIET, "sleep": FAKE_QUIET, "sudo": FAKE_QUIET}

    def setUp(self):
        super().setUp()
        (self.home / ".config/agent-vm/db.env").write_text(
            f"AGENT_DB_URI=mongodb://agent-vm1:{DB_PASSWORD}@192.168.122.1:27017/agents?authSource=admin\n")
        self.base = self.home / ".local/share/agent-monitor"
        self.installed = self.base / "collector"
        self.runtime = self.home / "run"
        self.runtime.mkdir()
        self.env["XDG_RUNTIME_DIR"] = str(self.runtime)
        (self.home / "linger").write_text("yes")
        self.send_collector()

    def send_collector(self):
        """What the host does: the collector of this checkout, packed, without its environment."""
        self.base.mkdir(parents=True, exist_ok=True)

        def wanted(info):
            return None if ".venv" in info.name.split("/") or "__pycache__" in info.name else info

        with tarfile.open(self.base / "collector.tgz", "w:gz") as archive:
            archive.add(ROOT / "monitor/collector", arcname="collector", filter=wanted)

    def enroll(self, name="agent-vm1", **extra_env):
        with ENROLL.open() as script:
            return subprocess.run([BASH, "-s", "--", name], stdin=script, env={**self.env, **extra_env},
                                  capture_output=True, text=True, check=False)

    def test_installs_and_starts_the_collector_when_fed_over_stdin(self):
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.installed / "agent_collector/__main__.py").is_file())
        self.assertTrue((self.installed / "uv.lock").is_file())
        self.assertTrue((self.installed / ".venv/bin/python").is_file())
        self.assertFalse((self.base / "collector.tgz").exists(), "the archive is used up")
        self.assertEqual(sorted(path.name for path in self.base.iterdir()), ["collector"])

        unit = (self.home / ".config/systemd/user/agent-collector.service").read_text()
        self.assertIn(f'ExecStart="{self.installed}/.venv/bin/python" -m agent_collector\n', unit)
        self.assertIn(f"WorkingDirectory={self.installed}\n", unit)
        self.assertIn("WantedBy=default.target", unit)

        (sync,) = self.calls("uv")
        self.assertEqual(sync["args"], ["sync", "--locked", "--quiet"])
        self.assertTrue(Path(sync["cwd"]).name.startswith("collector.new."), "installed next to the running copy")
        commands = [" ".join(call["args"]) for call in self.calls("systemctl")]
        self.assertEqual(commands, ["--user daemon-reload", "--user enable agent-collector.service",
                                    "--user restart agent-collector.service",
                                    "--user is-active --quiet agent-collector.service"])
        self.assertEqual(self.calls("sudo"), [], "nothing here needs root")
        self.assertNotIn(DB_PASSWORD, result.stdout + result.stderr + unit)

    def test_a_second_run_replaces_the_collector_completely(self):
        self.assertEqual(self.enroll().returncode, 0)
        (self.installed / "agent_collector/left_over.py").write_text("old")
        self.send_collector()
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.installed / "agent_collector/left_over.py").exists())
        self.assertEqual(sorted(path.name for path in self.base.iterdir()), ["collector"])

    def test_a_failed_update_leaves_the_old_collector_in_place(self):
        self.assertEqual(self.enroll().returncode, 0)
        (self.installed / "agent_collector/marker.py").write_text("the running version")
        restarts = len([call for call in self.calls("systemctl") if "restart" in call["args"]])
        self.send_collector()
        result = self.enroll(FAKE_UV_FAILS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not install the collector's packages", result.stderr)
        self.assertTrue((self.installed / "agent_collector/marker.py").exists())
        self.assertEqual([path.name for path in self.base.glob("collector.new.*")], [])
        self.assertEqual(len([call for call in self.calls("systemctl") if "restart" in call["args"]]), restarts)

    def test_a_collector_that_does_not_start_from_its_place_is_taken_back(self):
        self.assertEqual(self.enroll().returncode, 0)
        (self.installed / "agent_collector/marker.py").write_text("the running version")
        self.send_collector()
        result = self.enroll(FAKE_PYTHON_BREAKS_IN="its final place")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the one that was there is back in place", result.stderr)
        self.assertTrue((self.installed / "agent_collector/marker.py").exists())
        self.assertEqual(sorted(path.name for path in self.base.iterdir()), ["collector", "collector.tgz"])

    def test_it_needs_the_database_login_first(self):
        (self.home / ".config/agent-vm/db.env").unlink()
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("./setup-host-db.sh --add-vm agent-vm1", result.stderr)
        self.assertFalse(self.installed.exists())
        self.assertEqual(self.calls("uv"), [])

    def test_it_needs_the_archive_from_the_host(self):
        (self.base / "collector.tgz").unlink()
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("./setup-host-monitor.sh --add-vm agent-vm1", result.stderr)

    def test_an_archive_with_something_else_is_refused(self):
        other = self.home / "other"
        (other / "docs").mkdir(parents=True)
        (other / "docs/readme.txt").write_text("not a collector")
        with tarfile.open(self.base / "collector.tgz", "w:gz") as archive:
            archive.add(other, arcname="collector")
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not hold the collector", result.stderr)
        self.assertFalse(self.installed.exists())

    def test_a_bad_vm_name_is_refused(self):
        result = self.enroll("agent vm; rm -rf ~")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid VM name", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_collector_that_stops_again_is_an_error_with_its_messages(self):
        result = self.enroll(FAKE_COLLECTOR_STOPS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("THE-LAST-MESSAGES", result.stderr)
        self.assertIn("did not stay running", result.stderr)

    def test_without_linger_it_says_how_to_keep_the_collector_running(self):
        (self.home / "linger").unlink()
        result = self.enroll(FAKE_LINGER_REFUSED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sudo loginctl enable-linger tester", result.stderr)

    def test_linger_is_turned_on_where_that_is_allowed(self):
        (self.home / "linger").unlink()
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("enable-linger tester", result.stderr)
        self.assertTrue((self.home / "linger").exists())

    def test_with_a_desktop_session_the_screen_no_longer_blanks(self):
        bus = self.runtime / "bus"
        if len(str(bus)) > 100:
            self.skipTest("the temporary directory's path is too long for a socket")
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(str(bus))
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = [call["args"] for call in self.calls("gsettings")]
        self.assertEqual(settings, [["set", "org.gnome.desktop.session", "idle-delay", "0"],
                                    ["set", "org.gnome.desktop.screensaver", "lock-enabled", "false"]])
        self.assertIn("no longer blanks", result.stdout)

    def test_without_a_desktop_session_it_says_where_to_turn_blanking_off(self):
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls("gsettings"), [])
        self.assertIn("Screen Blank", result.stderr)


class HostScriptTests(Sandbox):
    fakes = {"mongosh": FAKE_MONGOSH, "ssh": FAKE_SSH, "sudo": FAKE_QUIET, "sleep": FAKE_QUIET}

    def setUp(self):
        super().setUp()
        self.settings = self.home / ".config/agent-vm/monitor.env"
        (self.home / ".config/agent-vm/host-db-admin.env").write_text(f"MONGO_ADMIN_PW={ADMIN_PASSWORD}\n")

    def read_settings(self):
        return dict(line.split("=", 1) for line in self.settings.read_text().splitlines() if "=" in line and not line.startswith("#"))

    def write_settings(self, **extra_env):
        return self.run_function('DB_URI="mongodb://_monitor:DBPW@127.0.0.1:27017/?authSource=admin"; '
                                 "VM_NETWORK=192.168.122.0/24; choose_password; write_settings", **extra_env)

    def test_the_help_needs_nothing_installed(self):
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--add-vm NAME", result.stdout)
        self.assertEqual(self.run_script("--no-such-option").returncode, 1)

    def test_the_settings_hold_a_hash_and_never_the_password(self):
        result = self.write_settings(MONITOR_PASSWORD=DASHBOARD_PASSWORD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        values = self.read_settings()
        self.assertTrue(auth.verify_password(DASHBOARD_PASSWORD, values["MONITOR_PASSWORD_HASH"]))
        self.assertGreaterEqual(len(values["MONITOR_SESSION_SECRET"]), 64)
        self.assertEqual((values["MONITOR_PORT"], values["MONITOR_BIND"], values["MONITOR_BLOCKED_NETS"]),
                         ("8080", "0.0.0.0", "192.168.122.0/24"))
        self.assertNotIn(DASHBOARD_PASSWORD, self.settings.read_text() + result.stdout + result.stderr)
        self.assertNotIn(values["MONITOR_PASSWORD_HASH"], result.stdout + result.stderr)

    def test_the_password_does_not_stay_in_the_environment_of_later_steps(self):
        result = self.run_function('choose_password; env | grep -c "^MONITOR_PASSWORD=" || true',
                                   MONITOR_PASSWORD=DASHBOARD_PASSWORD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines()[-1], "0")

    def test_settings_added_by_hand_survive_a_run(self):
        self.assertEqual(self.write_settings(MONITOR_PASSWORD=DASHBOARD_PASSWORD).returncode, 0)
        with self.settings.open("a") as stream:
            stream.write("# my note\nMONITOR_SCREENSHOT_CMD=/usr/local/bin/shot {domain} {out}\n")
        result = self.write_settings()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_settings()["MONITOR_SCREENSHOT_CMD"], "/usr/local/bin/shot {domain} {out}")
        self.assertEqual(self.write_settings().returncode, 0)
        self.assertEqual(self.settings.read_text().count("MONITOR_SCREENSHOT_CMD="), 1, "kept once, not once more per run")
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual([path.name for path in self.settings.parent.glob("monitor.env.*")], [])

    def test_a_second_run_keeps_the_secrets_and_remembers_the_choices(self):
        self.assertEqual(self.write_settings(MONITOR_PASSWORD=DASHBOARD_PASSWORD, MONITOR_PORT="9000").returncode, 0)
        first = self.read_settings()
        result = self.write_settings()     # no password given and no terminal: it must not ask
        self.assertEqual(result.returncode, 0, result.stderr)
        second = self.read_settings()
        self.assertEqual(second, first)
        self.assertEqual(second["MONITOR_PORT"], "9000")
        third = self.write_settings(MONITOR_PORT="9100", MONITOR_BIND="127.0.0.1")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual((self.read_settings()["MONITOR_PORT"], self.read_settings()["MONITOR_BIND"]), ("9100", "127.0.0.1"))
        self.assertEqual(self.read_settings()["MONITOR_PASSWORD_HASH"], first["MONITOR_PASSWORD_HASH"])

    def test_without_a_terminal_and_without_a_password_it_says_what_to_do(self):
        result = self.write_settings()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MONITOR_PASSWORD", result.stderr)
        self.assertFalse(self.settings.exists())

    def test_a_short_password_is_refused(self):
        result = self.write_settings(MONITOR_PASSWORD="short")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("at least 10 characters", result.stderr)
        self.assertFalse(self.settings.exists())

    def test_a_new_password_changes_only_the_hash(self):
        self.assertEqual(self.write_settings(MONITOR_PASSWORD=DASHBOARD_PASSWORD).returncode, 0)
        before = self.read_settings()
        result = self.run_script("--set-password", MONITOR_PASSWORD="another long password")
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.read_settings()
        self.assertTrue(auth.verify_password("another long password", after["MONITOR_PASSWORD_HASH"]))
        self.assertFalse(auth.verify_password(DASHBOARD_PASSWORD, after["MONITOR_PASSWORD_HASH"]))
        self.assertEqual({k: v for k, v in after.items() if k != "MONITOR_PASSWORD_HASH"},
                         {k: v for k, v in before.items() if k != "MONITOR_PASSWORD_HASH"})
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.calls("sudo")[-1]["args"], ["systemctl", "restart", "agent-monitor"])
        self.assertNotIn("another long password", result.stdout + result.stderr + self.settings.read_text())

    def test_the_database_login_is_made_without_a_password_in_any_argument(self):
        result = self.run_function('ensure_db_login; printf "%s\\n" "$DB_URI" > "$HOME/uri"')
        self.assertEqual(result.returncode, 0, result.stderr)
        (call,) = self.calls("mongosh")
        password = call["env"]["MON_PW"]
        self.assertEqual(len(password), 48)
        self.assertEqual((call["env"]["MON_LOGIN"], call["env"]["MON_DB"], call["env"]["MONGO_ADMIN_PW"]),
                         ("_monitor", "agents_monitor", ADMIN_PASSWORD))
        for secret in (password, ADMIN_PASSWORD):
            self.assertNotIn(secret, " ".join(call["args"]))
            self.assertNotIn(secret, result.stdout + result.stderr)
        script = call["args"][-1]
        self.assertIn('actions: ["insert", "update"]', script)       # what a VM may do: no reading
        self.assertIn('{role: "read", db: db.getName()}', script)    # the agents' own records: reading only
        self.assertEqual((self.home / "uri").read_text().strip(),
                         f"mongodb://_monitor:{password}@127.0.0.1:27017/?authSource=admin&directConnection=true")

    def test_the_database_password_is_kept_from_one_run_to_the_next(self):
        self.settings.write_text("MONITOR_DB_URI=mongodb://_monitor:0123abcd@127.0.0.1:27017/?authSource=admin&directConnection=true\n")
        self.assertEqual(self.run_function("ensure_db_login").returncode, 0)
        self.assertEqual(self.calls("mongosh")[0]["env"]["MON_PW"], "0123abcd")

    def add_vm(self, *args, **extra_env):
        self.settings.write_text("MONITOR_PORT=8080\n")
        return self.run_script("--add-vm", *args, **extra_env)

    def test_add_vm_grants_access_sends_the_collector_and_waits_for_its_report(self):
        result = self.add_vm("agent-vm1", "henrik@10.0.0.5")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("agent-vm1 reports to the monitor", result.stdout)

        probe, copy, enroll = self.calls("ssh")
        self.assertEqual(probe["args"][0], "henrik@10.0.0.5")
        self.assertEqual(copy["stdin_head"], "1f8b", "the collector travels as a gzip archive")
        self.assertGreater(copy["stdin_bytes"], 10_000)
        self.assertLess(copy["stdin_bytes"], 2_000_000, "without its Python environment")
        self.assertIn("collector.tgz", copy["args"][-1])
        self.assertEqual(enroll["args"], ["henrik@10.0.0.5", "bash", "-s", "--", "agent-vm1"])
        self.assertTrue(enroll["stdin_text"].startswith("#!/usr/bin/env bash\n# Runs INSIDE a VM"))

        grant = next(call for call in self.calls("mongosh") if "grantRolesToUser" in call["args"][-1])
        self.assertEqual((grant["env"]["VM"], grant["env"]["ROLE"]), ("agent-vm1", "agentMonitorWriter"))
        for call in self.calls("mongosh"):
            self.assertEqual(call["stdin"], "", "mongosh must not read what is meant for others")
            self.assertNotIn(ADMIN_PASSWORD, " ".join(call["args"]))
        self.assertNotIn(ADMIN_PASSWORD, result.stdout + result.stderr)

    def test_add_vm_needs_the_database_login_of_the_vm(self):
        result = self.add_vm("agent-vm1", FAKE_VM_LOGIN="no")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("./setup-host-db.sh --add-vm agent-vm1", result.stderr)
        self.assertEqual(self.calls("ssh"), [])

    def test_add_vm_says_when_the_vm_cannot_be_reached(self):
        result = self.add_vm("agent-vm1", FAKE_SSH_RC="255")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot reach 'agent-vm1' over SSH", result.stderr)
        self.assertEqual(len(self.calls("ssh")), 1)
        self.assertFalse(any("grantRolesToUser" in call["args"][-1] for call in self.calls("mongosh")))

    def test_add_vm_reports_a_collector_that_never_reports(self):
        result = self.add_vm("agent-vm1", FAKE_REPORTS_AFTER="1000")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no report arrived", result.stderr)
        self.assertIn("journalctl --user -u agent-collector", result.stderr)

    def test_add_vm_refuses_bad_names_and_a_missing_installation(self):
        for name in ("", "bad name", "-leading-dash", "a;b"):
            result = self.add_vm(name)
            self.assertNotEqual(result.returncode, 0, name)
            self.assertIn("usage:", result.stderr)
        self.settings.unlink()
        result = self.run_script("--add-vm", "agent-vm1")
        self.assertIn("not installed on this machine yet", result.stderr)
        self.assertEqual(self.calls("ssh"), [])

    def test_without_the_shared_database_it_points_to_its_setup(self):
        (self.home / ".config/agent-vm/host-db-admin.env").unlink()
        result = self.add_vm("agent-vm1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("./setup-host-db.sh first", result.stderr)


# The tools the check asks, answering as they do on a host where everything is in order.
FAKE_SUDO = '#!/bin/sh\nexec "$@"\n'

FAKE_SYSTEM_TOOLS = '#!/usr/bin/env python3\nimport os, pathlib, sys\nname, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]\n' + r"""
if os.environ.get("FAKE_NOTHING_RUNS") and name in ("systemctl", "ss", "curl"):
    if name == "systemctl":
        print("inactive")
    if name == "curl":
        print("000", end="")
    sys.exit(3 if name != "ss" else 0)
if name == "systemctl":
    print("active")
elif name == "ss":
    print("LISTEN 0      2048         0.0.0.0:8080       0.0.0.0:*")
elif name == "curl":
    from_the_vm_network = "--interface" in args
    print(os.environ.get("FAKE_VM_ANSWER", "403") if from_the_vm_network else "401", end="")
elif name == "ip":
    if "addr" in args:
        print("3: virbr0    inet 192.168.122.1/24 brd 192.168.122.255 scope global virbr0")
    else:
        print("1.1.1.1 via 192.168.1.1 dev wlp2s0 src 192.168.1.23 uid 1000")
elif name == "ufw":
    print("Status: active")
    print()
    print("To                         Action      From")
    print("--                         ------      ----")
    rules = ["8080/tcp on virbr0         DENY        Anywhere                   # agent VMs must not reach the monitor",
             "8080/tcp                   ALLOW       192.168.0.0/16             # agent monitor, private networks only"]
    print("\n".join(reversed(rules) if os.environ.get("FAKE_UFW_DENY_LAST") else rules))
elif name == "tailscale":
    if args[:1] == ["status"]:
        print('{"Self": {"DNSName": "laptop.tail1234.ts.net."}}')
    elif args[:2] == ["serve", "status"]:
        print("https://laptop.tail1234.ts.net (tailnet only)")
        print("|-- / proxy http://127.0.0.1:8080")
"""


class CheckTests(Sandbox):
    """`--check` with the answers of a healthy host, and of one where nothing runs."""

    fakes = {"sudo": FAKE_SUDO, **{name: FAKE_SYSTEM_TOOLS for name in ("systemctl", "ss", "curl", "ip", "ufw", "tailscale")}}

    def check(self, **extra_env):
        result = subprocess.run([BASH, str(HOST), "--check"], cwd=ROOT, env={**self.env, "DB_BRIDGE": "virbr0", **extra_env},
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
        lines = {}
        for line in result.stdout.splitlines():
            for label in ("agent-monitor", "listening on", "login", "agent VMs", "database, VMs", "ufw", "your network", "Tailscale"):
                if line.startswith(f"  {label} "):
                    lines[label] = line[len(label) + 2:].strip()
        return result, lines

    def test_a_healthy_host(self):
        result, lines = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("running", lines["agent-monitor"])
        self.assertEqual(lines["listening on"], "0.0.0.0:8080")
        self.assertIn("asked for", lines["login"])
        self.assertIn("refused (answer 403 on virbr0)", lines["agent VMs"])
        self.assertIn("denies port 8080 on virbr0", lines["ufw"])
        self.assertEqual(lines["your network"], "http://192.168.1.23:8080")
        self.assertEqual(lines["Tailscale"], "https://laptop.tail1234.ts.net")
        self.assertIn("not installed yet", lines["database, VMs"])     # this sandbox has no settings file
        self.assertNotIn("EXPOSED", result.stdout)

    def test_an_answer_to_the_vm_network_is_called_out(self):
        result, lines = self.check(FAKE_VM_ANSWER="401")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("EXPOSED", lines["agent VMs"])

    def test_a_deny_rule_below_the_allow_rule_is_called_out(self):
        result, lines = self.check(FAKE_UFW_DENY_LAST="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("comes after a rule that allows it", lines["ufw"])

    def test_the_remembered_port_and_tailscale_only(self):
        (self.home / ".config/agent-vm/monitor.env").write_text("MONITOR_PORT=9000\nMONITOR_BIND=127.0.0.1\n")
        result, lines = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Tailscale only", lines["your network"])
        self.assertIn("without the rule that denies port 9000", lines["ufw"])
        self.assertIn("not serving the monitor", lines["Tailscale"])    # the fake serves port 8080

    def test_nothing_runs_and_the_check_still_finishes(self):
        result, lines = self.check(FAKE_NOTHING_RUNS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("inactive", lines["agent-monitor"])
        self.assertIn("nothing", lines["listening on"])
        self.assertIn("answered 000", lines["login"])
        self.assertIn("cannot connect", lines["agent VMs"])

    def test_without_any_of_the_tools_the_check_still_finishes(self):
        # Deleting a fake would let the real tool in /usr/bin answer, and on a host with
        # the monitor installed it reports the real service. A fake that fails as a
        # missing command does is "not installed" on every machine. tailscale goes
        # altogether: the check asks `command -v` for it.
        for name in ("systemctl", "ss", "ip", "ufw"):
            (self.home / "bin" / name).write_text('#!/bin/sh\necho "$0: command not found" >&2\nexit 127\n')
        (self.home / "bin" / "tailscale").unlink()
        result, lines = self.check(FAKE_NOTHING_RUNS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("missing", lines["agent-monitor"])
        self.assertIn("not tested", lines["agent VMs"])
        self.assertIn("no network connection", lines["your network"])
        self.assertIn("not installed", lines["Tailscale"])
        self.assertNotIn("ufw", lines)


FAKE_UFW = RECORD + """
record()
if sys.argv[1:] == ["status"]:
    print("Status: " + os.environ.get("FAKE_UFW_STATE", "active"))
"""


class FirewallTests(Sandbox):
    fakes = {"sudo": FAKE_SUDO, "ufw": FAKE_UFW}
    DENY = "deny in on virbr0 to any port 8080 proto tcp"

    def rules(self, **extra_env):
        result = self.run_function("open_firewall", **{"DB_BRIDGE": "virbr0", **extra_env})
        self.assertEqual(result.returncode, 0, result.stderr)
        return [" ".join(call["args"]) for call in self.calls("ufw") if call["args"] != ["status"]]

    def test_the_vms_are_denied_before_anything_is_allowed(self):
        rules = self.rules()
        self.assertEqual(rules[0], f"delete {self.DENY}")
        self.assertEqual(rules[1], f"prepend {self.DENY} comment agent VMs must not reach the monitor")
        self.assertEqual([rule.split(" comment ")[0] for rule in rules[2:]],
                         [f"allow from {net} to any port 8080 proto tcp" for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")])
        for rule in rules:
            self.assertNotRegex(rule, r"allow (in )?(from any|to any port \d+$)|allow \d+", "never open to everyone")

    def test_tailscale_only_opens_nothing_and_closes_what_was_open(self):
        rules = self.rules(MONITOR_BIND="127.0.0.1")
        self.assertEqual(rules[1].split(" comment ")[0], f"prepend {self.DENY}")
        self.assertEqual(len(rules), 5)
        self.assertTrue(all(rule.startswith("delete allow from ") for rule in rules[2:]), rules)

    def test_another_port_closes_the_old_one(self):
        (self.home / ".config/agent-vm/monitor.env").write_text("MONITOR_PORT=8080\n")
        rules = self.rules(MONITOR_PORT="9000")
        self.assertEqual(rules[0], f"delete {self.DENY}")
        self.assertEqual(rules[1:4], [f"delete allow from {net} to any port 8080 proto tcp"
                                      for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")])
        self.assertEqual(rules[5].split(" comment ")[0], "prepend deny in on virbr0 to any port 9000 proto tcp")
        self.assertTrue(all(" port 9000 " in rule for rule in rules[4:]), rules)

    def test_an_inactive_firewall_is_left_alone(self):
        self.assertEqual(self.rules(FAKE_UFW_STATE="inactive"), [])


if __name__ == "__main__":
    unittest.main()
