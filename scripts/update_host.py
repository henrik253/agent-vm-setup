"""Poll only successful push runs in the upstream repository."""

import hashlib
import json
import re
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path.home() / ".local/state/agent-updates"
REPO = "henrik253/agent-vm-setup"
SSH = ["ssh", "-oBatchMode=yes", "-oConnectTimeout=6", "-oStrictHostKeyChecking=yes"]
MACHINES = ("laptop", "agent-vm1", "agent-vm2")


def api(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"], timeout=120)


def latest():
    runs = json.loads(
        api(
            "actions/workflows/deploy.yml/runs?branch=main&event=push&status=success&per_page=10"
        )
    )
    run = max(runs["workflow_runs"], key=lambda r: r["run_number"])
    sha = run["head_sha"]
    if (
        run["head_repository"]["full_name"] != REPO
        or run["event"] != "push"
        or run["head_branch"] != "main"
        or run["conclusion"] != "success"
        or not re.fullmatch("[a-f0-9]{40}", sha)
    ):
        raise ValueError("Untrusted workflow")
    path = ROOT / sha
    if not path.exists():
        items = json.loads(api(f"actions/runs/{run['id']}/artifacts"))["artifacts"]
        (artifact,) = [i for i in items if i["name"] == "release" and not i["expired"]]
        data = api(f"actions/artifacts/{artifact['id']}/zip")
        if artifact["digest"] != "sha256:" + hashlib.sha256(data).hexdigest():
            raise ValueError("Artifact digest mismatch")
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            stage = Path(tmp) / "stage"
            stage.mkdir()
            zipped = Path(tmp) / "build.zip"
            zipped.write_bytes(data)
            with zipfile.ZipFile(zipped) as z:
                (stage / "release.tar").write_bytes(z.read("release.tar"))
            with tarfile.open(stage / "release.tar") as archive:
                archive.extractall(stage, filter="data")
            if (stage / "revision").read_text().strip() != sha:
                raise ValueError("Revision mismatch")
            stage.rename(path)
    return sha, run["head_commit"]["message"].splitlines()[0][:160]


def switch(path):
    link = ROOT / "next"
    link.unlink(missing_ok=True)
    link.symlink_to(path)
    link.replace(ROOT / "current")
    subprocess.run(
        ["sudo", "-n", "/usr/bin/systemctl", "restart", "agent-monitor.service"],
        check=True,
        timeout=90,
    )
    for _ in range(20):
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{(ROOT / 'port').read_text().strip()}/api/me",
                timeout=2,
            ) as r:
                if "authenticated" in json.load(r):
                    return
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError("Dashboard health check failed")


def host(path):
    subprocess.run(
        ["uv", "sync", "--locked"], cwd=path / "monitor/server", check=True, timeout=180
    )
    old = (ROOT / "current").resolve(strict=True)
    try:
        switch(path)
    except Exception:
        switch(old)
        raise
    return "Installed"


def vm(machine, path):
    args = SSH + [
        machine,
        "python3",
        ".local/state/agent-updates/update_vm.py",
        path.name,
    ]
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=False
    ) as proc:
        first = proc.stdout.readline().decode().strip()
        if first != "READY":
            proc.stdin.close()
            return first or "Offline or needs enrollment"
        try:
            output, _ = proc.communicate(
                (path / "release.tar").read_bytes(), timeout=420
            )
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        if proc.returncode == 255:
            return "Connection lost. Checking again next cycle"
        if proc.returncode:
            raise RuntimeError("VM installation failed. Check rollback logs")
        return output.decode().strip()


def save(data):
    tmp = ROOT / "status.tmp"
    tmp.write_text(json.dumps(data))
    tmp.replace(ROOT / "status.json")


def tick():
    file = ROOT / "status.json"
    data = (
        json.loads(file.read_text())
        if file.exists()
        else {"machines": {}, "history": []}
    )
    try:
        sha, title = latest()
        data.update(available=sha, title=title, error="")
    except (
        ValueError,
        KeyError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
        tarfile.TarError,
        zipfile.BadZipFile,
    ) as e:
        data["error"] = str(e)
        save(data)
        return
    for machine in MACHINES:
        row = data["machines"].setdefault(machine, {})
        command = ROOT / ("command-" + machine)
        if command.exists():
            action = command.read_text()
            command.unlink()
            row["paused"] = action in ("pause", "rollback")
            row["failed"] = None
            row["rollback"] = action == "rollback" and bool(row.get("previous"))
        target = row.get("previous") if row.get("rollback") else sha
        if (
            (row.get("paused") and not row.get("rollback"))
            or row.get("failed") == target
            or row.get("installed") == target
        ):
            continue
        row["status"] = "Checking readiness"
        save(data)
        try:
            result = (
                host(ROOT / target)
                if machine == "laptop"
                else vm(machine, ROOT / target)
            )
            if result == "Installed":
                row.update(
                    previous=row.get("installed"),
                    installed=target,
                    updated=int(time.time()),
                    rollback=False,
                )
        except (
            ValueError,
            KeyError,
            OSError,
            RuntimeError,
            subprocess.SubprocessError,
            tarfile.TarError,
            zipfile.BadZipFile,
        ) as e:
            result = str(e)
            row.update(failed=target, rollback=False)
        row["status"] = result
        if result == "Installed" or row.get("failed"):
            data["history"] = [
                [int(time.time()), machine, target, result],
                *data["history"][:49],
            ]
        save(data)
    save(data)


if __name__ == "__main__":
    tick()
