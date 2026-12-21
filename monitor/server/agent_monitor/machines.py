"""Which machine everything runs on: this host, and the VMs that libvirt runs on it.

The collectors report a VM's name and nothing about where that VM lives. The host knows:
it is the machine this server runs on, and `virsh` lists its VMs. A VM that reports to the
database but that libvirt here does not know runs somewhere else.
"""

from __future__ import annotations

import asyncio
import os
import platform
import time
from pathlib import Path

CACHE_SECONDS = 10.0
TIMEOUT_SECONDS = 10.0
# virDomainState, as `virsh domstats` prints it.
STATES = {1: "running", 2: "blocked", 3: "paused", 4: "shutting down", 5: "off", 6: "crashed", 7: "suspended"}


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


def host_facts(root: Path = Path("/")) -> dict:
    """Name, model, system and load of the machine this server runs on."""
    release = dict(line.split("=", 1) for line in _read(root / "etc/os-release").splitlines() if "=" in line)
    dmi = root / "sys/class/dmi/id"
    # Lenovo writes the name people know into product_version, others into product_name.
    version, product = _read(dmi / "product_version"), _read(dmi / "product_name")
    model = version if version.lower().startswith(("thinkpad", "ideapad", "thinkcentre", "yoga", "legion")) else product
    memory = {}
    for line in _read(root / "proc/meminfo").splitlines():
        name, _, value = line.partition(":")
        if name in ("MemTotal", "MemAvailable") and value.split():
            memory[name] = int(value.split()[0]) // 1024
    cpu = next((line.partition(":")[2].strip() for line in _read(root / "proc/cpuinfo").splitlines()
                if line.startswith("model name")), "")
    load = _read(root / "proc/loadavg").split()[:3]
    return {
        "name": platform.node(),
        "model": model or None,
        "os": release.get("PRETTY_NAME", "").strip('"') or platform.system(),
        "cpu": cpu or None,
        "cpus": os.cpu_count(),
        "load": [float(value) for value in load] or None,
        "mem": {"total_mb": memory.get("MemTotal"), "available_mb": memory.get("MemAvailable")},
        # A chassis with a battery is a laptop.
        "laptop": any((root / "sys/class/power_supply").glob("BAT*")),
    }


def parse_domstats(text: str) -> dict[str, dict]:
    """The VMs in the output of `virsh domstats --state --vcpu --balloon`, by domain name."""
    domains: dict[str, dict] = {}
    current: dict = {}
    for line in text.splitlines():
        if line.startswith("Domain:"):
            current = {"state": "unknown", "cpus": None, "memory_mb": None}
            domains[line.partition(":")[2].strip().strip("'")] = current
            continue
        key, _, value = line.strip().partition("=")
        if not value.isdigit():
            continue
        if key == "state.state":
            current["state"] = STATES.get(int(value), "unknown")
        elif key == "vcpu.current":
            current["cpus"] = int(value)
        elif key == "balloon.maximum":
            current["memory_mb"] = int(value) // 1024
    return domains


def place(reporting, domains: dict[str, dict] | None, names: dict[str, str]) -> list[dict]:
    """Every known VM and where it runs.

    `reporting` are the VMs with a collector, `domains` what libvirt lists (None: it could
    not be asked), `names` maps a VM's name to its libvirt domain where the two differ.
    `on` is "host" (a VM of this machine), "separate" (some other machine) or "unknown".
    """
    reporting = set(reporting)
    vm_of = {domain: vm for vm, domain in names.items()}
    result = {}
    for domain, facts in (domains or {}).items():
        vm = vm_of.get(domain, domain)
        result[vm] = {"vm": vm, "domain": domain, "on": "host", "reports": vm in reporting, **facts}
    for vm in reporting - set(result):
        # Not listed. A name the settings map to a domain belongs here all the same.
        on = "host" if vm in names else "unknown" if domains is None else "separate"
        result[vm] = {"vm": vm, "domain": names.get(vm), "on": on, "reports": True,
                      "state": "unknown", "cpus": None, "memory_mb": None}
    return [result[vm] for vm in sorted(result)]


class Machines:
    def __init__(self, libvirt_uri: str):
        self.libvirt_uri = libvirt_uri
        self._lock = asyncio.Lock()
        self._cached: tuple[float, dict[str, dict] | None, str | None] | None = None

    async def domains(self) -> tuple[dict[str, dict] | None, str | None]:
        """(what libvirt lists, None) or (None, why it could not be asked)."""
        async with self._lock:
            if self._cached and time.monotonic() - self._cached[0] < CACHE_SECONDS:
                return self._cached[1], self._cached[2]
            found, problem = await self._ask()
            self._cached = (time.monotonic(), found, problem)
            return found, problem

    async def _ask(self) -> tuple[dict[str, dict] | None, str | None]:
        try:
            process = await asyncio.create_subprocess_exec(
                "virsh", "-c", self.libvirt_uri, "domstats", "--state", "--vcpu", "--balloon",
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "LC_ALL": "C"})
        except OSError:
            return None, "virsh cannot be run on this machine"
        try:
            out, errors = await asyncio.wait_for(process.communicate(), TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return None, "virsh took too long to list the VMs"
        if process.returncode != 0:
            message = errors.decode(errors="replace").strip().splitlines()
            return None, message[-1][:200] if message else "virsh failed"
        return parse_domstats(out.decode(errors="replace")), None
