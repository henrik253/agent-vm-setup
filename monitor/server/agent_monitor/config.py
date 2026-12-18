"""Settings of the monitor server.

They come from ~/.config/agent-vm/monitor.env, which setup-host-monitor.sh writes with
mode 0600, and from the environment, which wins. The file holds plain KEY=value lines;
it is read, never executed.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path

ENV_FILE = ".config/agent-vm/monitor.env"
PACKAGE_DIR = Path(__file__).resolve().parent


class ConfigError(Exception):
    pass


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.removeprefix("export ").partition("=")
        if not separator:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name.strip()] = value
    return values


def parse_networks(text: str) -> list:
    networks = []
    for part in text.replace(",", " ").split():
        try:
            networks.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            raise ConfigError(f"MONITOR_BLOCKED_NETS: '{part}' is not a network like 192.168.122.0/24")
    return networks


def parse_domains(text: str) -> dict[str, str]:
    """ "agent-vm1=ubuntu26.04,agent-vm2=second" -> {"agent-vm1": "ubuntu26.04", ...}"""
    domains = {}
    for part in text.replace(",", " ").split():
        vm, separator, domain = part.partition("=")
        if not separator or not vm or not domain:
            raise ConfigError(f"MONITOR_VM_DOMAINS: '{part}' is not NAME=DOMAIN")
        domains[vm] = domain
    return domains


@dataclass
class Settings:
    db_uri: str
    password_hash: str
    session_secret: str
    bind: str = "0.0.0.0"
    port: int = 8080
    # Clients from these networks are refused: the bridge the agent VMs sit on.
    blocked_networks: list = field(default_factory=list)
    libvirt_uri: str = "qemu:///system"
    vm_domains: dict[str, str] = field(default_factory=dict)
    # Optional replacement for the virsh call, with {domain} and {out}; for other
    # hypervisors and for development.
    screenshot_command: str = ""
    retention_days: int = 30
    usage_retention_days: int = 180
    web_dir: Path = PACKAGE_DIR.parent.parent / "web" / "dist"
    # The repo checkout the server runs from: its tools/ and jobs/ catalogs.
    repo_dir: Path = PACKAGE_DIR.parent.parent.parent
    monitor_db: str = "agents_monitor"
    agents_db: str = "agents"

    @classmethod
    def load(cls, environ=None, env_file: Path | None = None) -> "Settings":
        environ = os.environ if environ is None else environ
        env_file = env_file or Path(environ.get("MONITOR_ENV_FILE") or Path.home() / ENV_FILE)
        values = {**read_env_file(env_file), **{k: v for k, v in environ.items() if k.startswith("MONITOR_")}}

        def required(name: str) -> str:
            if not values.get(name):
                raise ConfigError(f"{name} is not set (expected in {env_file}; run setup-host-monitor.sh)")
            return values[name]

        def number(name: str, default: int, low: int, high: int) -> int:
            raw = values.get(name)
            if not raw:
                return default
            try:
                value = int(raw)
            except ValueError:
                raise ConfigError(f"{name}: '{raw}' is not a number")
            if not low <= value <= high:
                raise ConfigError(f"{name}: {value} is outside {low}..{high}")
            return value

        secret = required("MONITOR_SESSION_SECRET")
        if len(secret) < 32:
            raise ConfigError("MONITOR_SESSION_SECRET is too short (at least 32 characters)")
        settings = cls(
            db_uri=required("MONITOR_DB_URI"),
            password_hash=required("MONITOR_PASSWORD_HASH"),
            session_secret=secret,
            bind=values.get("MONITOR_BIND") or "0.0.0.0",
            port=number("MONITOR_PORT", 8080, 1, 65535),
            blocked_networks=parse_networks(values.get("MONITOR_BLOCKED_NETS", "")),
            libvirt_uri=values.get("MONITOR_LIBVIRT_URI") or "qemu:///system",
            vm_domains=parse_domains(values.get("MONITOR_VM_DOMAINS", "")),
            screenshot_command=values.get("MONITOR_SCREENSHOT_CMD", ""),
            retention_days=number("MONITOR_RETENTION_DAYS", 30, 1, 3650),
        )
        if values.get("MONITOR_WEB_DIR"):
            settings.web_dir = Path(values["MONITOR_WEB_DIR"])
        if values.get("MONITOR_REPO_DIR"):
            settings.repo_dir = Path(values["MONITOR_REPO_DIR"])
        return settings


def is_blocked(address: str | None, networks: list) -> bool:
    """Whether a client address lies in one of the refused networks."""
    if not address or not networks:
        return False
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return True  # an address we cannot read is not let in while a block list is set
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == network.version and ip in network for network in networks)
