"""Starts the monitor server: `python -m agent_monitor`.

Settings come from ~/.config/agent-vm/monitor.env (see config.py).
"""

from __future__ import annotations

import logging
import sys

from .config import ConfigError, Settings


def check(settings: Settings) -> int:
    """What `setup-host-monitor.sh --check` shows about the database, the VMs and their
    screens. One line per fact: level (ok, bad or note), label and text, tab-separated."""
    import asyncio
    from datetime import datetime, timezone

    from pymongo import MongoClient
    from pymongo.errors import PyMongoError

    from .screens import ScreenError, Screens
    from .status import vm_online

    def line(level: str, label: str, text: str) -> None:
        print(f"{level}\t{label}\t{text}")

    failed = 0
    client = MongoClient(settings.db_uri, tz_aware=True, serverSelectionTimeoutMS=5000, appname="agent-monitor-check")
    try:
        vms = list(client[settings.monitor_db]["vms"].find().sort("_id", 1))
        client[settings.agents_db]["worklog"].find_one({}, {"_id": 1})
    except PyMongoError as error:
        line("bad", "database login", f"does not work ({type(error).__name__})")
        return 1
    finally:
        client.close()
    line("ok", "database login", "works")

    if not vms:
        line("note", "VMs", "none reports yet (--add-vm NAME)")
    screens = Screens(settings.libvirt_uri, settings.vm_domains, settings.screenshot_command)
    now = datetime.now(timezone.utc)
    for vm in vms:
        name, seen = str(vm["_id"]), vm.get("seen_at")
        age = f"{int((now - seen).total_seconds())}s ago" if isinstance(seen, datetime) else "never"
        about = f"collector {vm.get('collector') or '?'}, last report {age}"
        if vm_online(vm, now):
            line("ok", name, about)
        else:
            failed += 1
            line("bad", name, f"{about}: the collector does not report")
        try:
            picture = asyncio.run(screens.jpeg(name, 480))
            line("ok", f"{name} screen", f"picture taken ({len(picture) // 1024} kB)")
        except ScreenError as error:
            failed += 1
            line("bad", f"{name} screen", str(error))
    return 1 if failed else 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings.load()
    except ConfigError as error:
        print(f"agent-monitor: {error}", file=sys.stderr)
        return 2
    if sys.argv[1:] == ["--check"]:
        return check(settings)
    if sys.argv[1:]:
        print("usage: python -m agent_monitor [--check]", file=sys.stderr)
        return 2

    import uvicorn

    from .app import create_app

    uvicorn.run(create_app(settings), host=settings.bind, port=settings.port, log_level="warning",
                # Addresses in X-Forwarded-For are judged in app.py, not rewritten here.
                proxy_headers=False, server_header=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
