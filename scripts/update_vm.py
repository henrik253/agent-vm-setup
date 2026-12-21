"""Run as the VM user. Accept a verified release from the host over SSH."""

import fcntl
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from update_gate import ROOT, identity, locked

HOME = Path.home()
units = HOME / ".config/systemd/user"
files = [
    HOME / ".config/agent-jobs",
    HOME / ".local/bin/agent-job",
    HOME / ".local/lib/agent-tools",
    HOME / ".local/share/agent-monitor/collector",
]
ctl = ["systemctl", "--user"]
os.environ["PATH"] = str(HOME / ".local/bin") + ":" + os.environ["PATH"]


def run(*args, **kw):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr, **kw)


def blockers(state):
    busy = []
    idle = {item for item in state.get("idle", {}).values() if item}
    for session, token in list(state["active"].items()):
        if token and not Path("/proc", token.split(":")[0]).exists():
            del state["active"][session]
    for pid in Path("/proc").glob("[0-9]*"):
        try:
            if pid.stat().st_uid != os.getuid():
                continue
            args = (
                pid.joinpath("cmdline")
                .read_bytes()
                .decode(errors="replace")
                .split("\0")
            )
            if not args[0]:
                continue
            cmd = Path(args[0]).name
            agent = cmd in ("claude", "codex", "codex-cli") or re.fullmatch(
                r"\d+\.\d+\.\d+", cmd
            )
            if (
                agent
                and args[1:2] != ["remote-control"]
                and identity(pid.name) not in idle
            ):
                busy.append(cmd)
        except (FileNotFoundError, ProcessLookupError):
            continue
    jobs = subprocess.check_output(
        [
            *ctl,
            "list-units",
            "--state=active,activating,deactivating",
            "--plain",
            "--no-legend",
            "agent-job-*.service",
        ],
        text=True,
    )
    if jobs.strip():
        busy.append("scheduled job")
    if state["active"]:
        busy.append(f"{len(state['active'])} open turns")
    return busy


def copy(src, dst):
    if src.is_dir():
        shutil.copytree(src, dst, symlinks=True)
    elif src.exists():
        shutil.copy2(src, dst)


def deploy(src):
    collector = src / "monitor/collector"
    run("uv", "sync", "--locked", cwd=collector)
    services = ["agent-collector"]
    for agent in ("claude", "codex"):
        unit = "agent-remote-" + agent
        if subprocess.call([*ctl, "is-active", "--quiet", unit]) == 0:
            services.append(unit)
    timers = list(units.glob("agent-job-*.timer"))
    paths = files + timers + list(units.glob("agent-job-*.service"))
    with tempfile.TemporaryDirectory(dir=ROOT) as backup:
        for i, path in enumerate(paths):
            copy(path, Path(backup) / str(i))

        def restart():
            run(*ctl, "daemon-reload")
            run(*ctl, "restart", *services, *(t.name for t in timers))
            time.sleep(5)
            for name in services + [t.name for t in timers]:
                run(*ctl, "is-active", "--quiet", name)

        try:
            shutil.rmtree(files[-1])
            copy(collector, files[-1])
            for name in ("mail", "vault"):
                target = files[2] / f"agent_{name}.py"
                if target.exists():
                    shutil.copy2(src / f"tools/agent-{name}" / target.name, target)
            run("bash", "-c", "source ./setup-agent-vm.sh; setup_jobs", cwd=src)
            marker = ROOT / "heartbeat"
            marker.unlink(missing_ok=True)
            restart()
            for _ in range(40):
                if marker.exists():
                    break
                time.sleep(1)
            else:
                raise RuntimeError("Missing collector heartbeat")
        except Exception:
            for i, path in enumerate(paths):
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
                copy(Path(backup) / str(i), path)
            restart()
            raise


def main(sha):
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("invalid revision")
    if not files[-1].is_dir() or not (ROOT / "enrolled").exists():
        print("Needs enrollment")
        return
    with locked() as state:
        state.update(pending=sha, until=time.time() + 180)
        busy = blockers(state)
    if busy:
        print("Waiting for " + ", ".join(sorted(set(busy))))
        return
    print("READY", flush=True)
    try:
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            src = Path(tmp)
            with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
                archive.extractall(src, filter="data")
            if (src / "revision").read_text().strip() != sha:
                raise ValueError("wrong revision")
            with locked() as state:
                if blockers(state):
                    print("Waiting for agents")
                    return
                state["until"] = time.time() + 600
            with (ROOT / "jobs.lock").open("a") as guard:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                deploy(src)
                (ROOT / "installed").write_text(sha)
        print("Installed")
    finally:
        with locked() as state:
            state.pop("pending", None)


if __name__ == "__main__":
    main(sys.argv[1])
