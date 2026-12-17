"""Command line of the collector.

  python -m agent_collector              run until stopped; store in the monitor's database
                                         with the login in ~/.config/agent-vm/db.env
  python -m agent_collector --once       one pass, then exit
  python -m agent_collector --summary    dry run: read the logs, print one line per session
  python -m agent_collector --print      dry run: print every record as a JSON line

The dry runs store nothing, need no database and keep no read positions.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .adapters import default_adapters
from .runner import Collector
from .store import MongoSink, PrintSink, SummarySink

DB_ENV = ".config/agent-vm/db.env"
STATE = ".local/state/agent-monitor/state.json"


def database_login(home: Path, environ=None) -> tuple[str, str | None]:
    """(connection string, VM name) from the login the host installed in this VM.

    AGENT_DB_URI in the environment takes the file's place; that is for development.
    """
    environ = os.environ if environ is None else environ
    path = home / DB_ENV
    uri = environ.get("AGENT_DB_URI", "")
    if not uri:
        try:
            lines = path.read_text().splitlines()
        except OSError:
            raise SystemExit(f"agent-collector: {path} is missing. On the host, run: ./setup-host-db.sh --add-vm NAME")
        uri = next((line.partition("=")[2].strip() for line in lines if line.startswith("AGENT_DB_URI=")), "")
    if not uri.startswith("mongodb"):
        raise SystemExit(f"agent-collector: {path} holds no database login (AGENT_DB_URI=mongodb://...)")
    # The login is named after the VM; that name is what the monitor shows.
    name = urlsplit(uri).username
    return uri, unquote(name) if name else None


def login_watch(home: Path):
    """A function that says whether the login file changed since this call.

    The host gives a VM a new database password by writing the file again
    (`setup-host-db.sh --add-vm`). The collector then ends, and systemd starts it again
    with the new login. Without this it would go on trying the old password.
    """
    path = home / DB_ENV

    def stamp():
        try:
            status = path.stat()
        except OSError:
            return None
        return status.st_mtime_ns, status.st_ino, status.st_size

    first = stamp()
    return lambda: stamp() != first


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent-collector", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="one pass, then exit")
    parser.add_argument("--summary", action="store_true", help="dry run: one line per session")
    parser.add_argument("--print", action="store_true", dest="print_records", help="dry run: records as JSON lines")
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to read (default: yours)")
    parser.add_argument("--vm", help="VM name (default: the database login's name, or the hostname in a dry run)")
    parser.add_argument("--agents", help="only these agents, comma-separated (default: all)")
    parser.add_argument("--backfill-days", type=float, default=7,
                        help="on first sight, take sessions changed within this many days (default 7)")
    parser.add_argument("--interval", type=float, default=2.0, help="seconds between passes (default 2)")
    parser.add_argument("--state", type=Path, help=f"where read positions are kept (default ~/{STATE})")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, stream=sys.stderr,
                        format="%(levelname)s %(message)s")
    adapters = default_adapters()
    if args.agents:
        wanted = {name.strip() for name in args.agents.split(",")}
        unknown = wanted - {adapter.name for adapter in adapters}
        if unknown:
            parser.error(f"unknown agent(s): {', '.join(sorted(unknown))}")
        adapters = [adapter for adapter in adapters if adapter.name in wanted]

    dry_run = args.summary or args.print_records
    if dry_run:
        sink = SummarySink() if args.summary else PrintSink()
        collector = Collector(args.home, sink, args.vm or socket.gethostname(), adapters,
                              state_path=None, backfill_days=args.backfill_days)
        while collector.poll()["more"]:
            pass
        if args.summary:
            sink.report()
        return 0

    uri, login_name = database_login(args.home)
    vm = args.vm or login_name
    if not vm:
        raise SystemExit("agent-collector: the database login names no user; say which VM this is with --vm NAME")
    collector = Collector(args.home, MongoSink(uri), vm, adapters,
                          state_path=args.state or args.home / STATE, backfill_days=args.backfill_days)
    if args.once:
        while collector.poll()["more"]:
            pass
        collector.heartbeat(force=True)
        return 0

    log = logging.getLogger("agent_collector")
    stopping = []
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopping.append(True))
    login_changed = login_watch(args.home)
    log.info("collector for %s started (%s)", vm, ", ".join(adapter.name for adapter in adapters))
    collector.run(args.interval, stop=lambda: bool(stopping) or login_changed())
    if not stopping:
        log.info("the database login changed; ending, so that the service starts again with the new one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
