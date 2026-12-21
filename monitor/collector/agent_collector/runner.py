"""The collector's loop: find the session logs, read what is new, hand it to the sink.

For every log file it keeps a read position and the adapter's parser state. Both move
forward only after the sink stored what was read. If the database is unreachable or the
collector is killed, the next pass reads the same lines again, and because every record
has a fixed id that changes nothing in the database.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .adapters import default_adapters
from .inventory import inventory
from .procs import running_agents, system_load
from .records import Batch
from .redact import Redactor, clean_batch, local_secrets

log = logging.getLogger("agent_collector")

STATE_VERSION = 1
DISCOVER_SECONDS = 10      # how often to look for new log files
HOT_SECONDS = 3600         # files changed this recently are checked on every pass
HEARTBEAT_SECONDS = 15
SECRETS_SECONDS = 300      # how often to re-read this VM's credential files
INVENTORY_SECONDS = 60     # how often to look at the installed tools and jobs
FORGET_DAYS = 30           # drop the state of files untouched for this long
CHUNK_BYTES = 4 << 20      # read at most this much of one file per pass ...
PASS_BYTES = 16 << 20      # ... and this much in total, so a backlog arrives in pieces


def read_lines(path: Path, offset: int, limit: int = CHUNK_BYTES) -> tuple[list[tuple[int, bytes]], int]:
    """Complete lines of path from offset on: ([(offset of the line, line)], next offset).

    A last line without its newline is still being written and is left for next time.
    """
    lines = []
    with path.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(limit)
        # One line longer than the limit (a pasted image, say): read on to its end.
        while data and b"\n" not in data:
            more = stream.read(limit)
            if not more:
                break
            data += more
    position = offset
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        if line.strip():
            lines.append((position, line))
        position += len(line)
    return lines, position


class Collector:
    def __init__(self, home: Path, sink, vm: str, adapters=None, state_path: Path | None = None,
                 backfill_days: float = 7, clock=time.time):
        self.home = home
        self.sink = sink
        self.vm = vm
        self.adapters = adapters if adapters is not None else default_adapters()
        self.state_path = state_path
        self.backfill_seconds = backfill_days * 86400
        self.clock = clock
        self.files: dict[str, dict] = {}
        self.redactor = Redactor()
        self._secrets_at = 0.0
        self._discovered: dict[str, list[Path]] = {}
        self._waiting: dict[str, list[Path]] = {}
        self._discovered_at = 0.0
        self._heartbeat_at = 0.0
        self._inventory: dict = {}
        self._inventory_at = float("-inf")
        self._backlog = False
        self._load_state()

    # ------------------------------------------------------------------ state file

    def _load_state(self) -> None:
        if not self.state_path:
            return
        try:
            data = json.loads(self.state_path.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            log.warning("state file %s is unreadable (%s): reading the logs from the start", self.state_path, error)
            return
        if isinstance(data, dict) and data.get("version") == STATE_VERSION and isinstance(data.get("files"), dict):
            self.files = data["files"]

    def _save_state(self) -> None:
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"version": STATE_VERSION, "files": self.files}))
        os.replace(temporary, self.state_path)

    # ------------------------------------------------------------------ one pass

    def _candidates(self, adapter, now: float, full: bool) -> list[Path]:
        if full:
            try:
                self._discovered[adapter.name] = list(adapter.discover(self.home))
            except OSError as error:
                log.warning("%s: cannot list the session logs: %s", adapter.name, error)
        if full:
            return self._discovered.get(adapter.name, [])
        # Between full looks: the tracked files that changed recently, and the files the
        # last look found but could not take up yet (empty, a first line still being
        # written, or a failed attempt to store).
        prefix = adapter.name + "|"
        hot = [Path(key[len(prefix):]) for key, entry in self.files.items()
               if key.startswith(prefix) and entry.get("mtime", 0) >= now - HOT_SECONDS]
        return hot + [path for path in self._waiting.get(adapter.name, []) if f"{prefix}{path}" not in self.files]

    def poll(self) -> dict:
        """Read what is new and store it. Returns counts; "more" means a backlog remains."""
        now = self.clock()
        if now - self._secrets_at >= SECRETS_SECONDS:
            self.redactor = Redactor(local_secrets(self.home))
            self._secrets_at = now
        # A backlog may sit in files that are not tracked yet, so it needs the full list.
        full = self._backlog or now - self._discovered_at >= DISCOVER_SECONDS
        if full:
            self._discovered_at = now

        batches: list[Batch] = []
        moved: dict[str, dict] = {}
        budget = PASS_BYTES
        stats = {"files": 0, "events": 0, "usage": 0, "more": False}

        for adapter in self.adapters:
            if full:
                self._waiting[adapter.name] = []
            for path in self._candidates(adapter, now, full):
                key = f"{adapter.name}|{path}"
                try:
                    stat = path.stat()
                except OSError:
                    continue
                entry = self.files.get(key)
                if entry is not None and (entry.get("ino") != stat.st_ino or stat.st_size < entry["offset"]):
                    entry = None  # replaced or cut short: it is a different file now
                if entry is None:
                    if stat.st_mtime < now - self.backfill_seconds:
                        continue
                    if full and stat.st_mtime >= now - HOT_SECONDS:
                        self._waiting[adapter.name].append(path)
                    entry = {"offset": 0, "ino": stat.st_ino, "state": adapter.new_state(path)}
                if stat.st_size <= entry["offset"]:
                    continue
                if budget <= 0:
                    stats["more"] = True
                    continue
                try:
                    lines, position = read_lines(path, entry["offset"], min(CHUNK_BYTES, max(budget, 1)))
                except OSError as error:
                    log.warning("cannot read %s: %s", path, error)
                    continue
                if position == entry["offset"]:
                    continue
                budget -= position - entry["offset"]
                if position < stat.st_size:
                    stats["more"] = True
                records = []
                for line_offset, line in lines:
                    try:
                        records.append((line_offset, json.loads(line)))
                    except ValueError:
                        continue  # not JSON: nothing to report from this line
                state = copy.deepcopy(entry["state"])
                try:
                    batch = adapter.parse(records, state)
                except Exception:  # a log line in a shape nobody expected must not stop the rest
                    log.exception("%s: could not parse new lines of %s; skipping them", adapter.name, path)
                    batch, state = Batch(adapter.name), entry["state"]
                moved[key] = {"offset": position, "ino": stat.st_ino, "mtime": stat.st_mtime, "state": state}
                if not batch.empty():
                    batches.append(clean_batch(batch, self.redactor))
                    stats["files"] += 1
                    stats["events"] += len(batch.events)
                    stats["usage"] += len(batch.usage)

        # Records that do not come from the session logs (titles kept in an index file).
        refreshed = []
        for adapter in self.adapters:
            refresh = getattr(adapter, "refresh", None)
            if not refresh:
                continue
            prefix = adapter.name + "|"
            tracked = [entry["state"].get("session") for key, entry in {**self.files, **moved}.items()
                       if key.startswith(prefix)]
            try:
                extra = refresh(self.home, [s for s in tracked if s])
            except OSError as error:
                log.warning("%s: %s", adapter.name, error)
                continue
            if extra and not extra.empty():
                batches.append(clean_batch(extra, self.redactor))
                refreshed.append((adapter, extra))

        if batches:
            self.sink.write(self.vm, batches)  # raises if it could not store them
            for batch in batches:
                if batch.limits:
                    self.sink.limits(self.vm, batch.agent, batch.limits)
        for adapter, extra in refreshed:
            adapter.refreshed(extra)
        if moved:
            self.files.update(moved)
        forgotten = self._forget(now) if full else False
        if moved or forgotten:
            self._save_state()
        self._backlog = stats["more"]
        return stats

    def _forget(self, now: float) -> bool:
        """Drop the state of files that are gone or untouched for a long time."""
        # Never sooner than the backfill reaches back, or a file would be dropped and
        # taken up again from its start on every pass.
        cutoff = now - max(FORGET_DAYS * 86400, 2 * self.backfill_seconds)
        gone = [key for key, entry in self.files.items()
                if entry.get("mtime", now) < cutoff or not Path(key.split("|", 1)[1]).exists()]
        for key in gone:
            del self.files[key]
        return bool(gone)

    # ------------------------------------------------------------------ heartbeat

    def heartbeat(self, force: bool = False) -> None:
        now = self.clock()
        if not force and now - self._heartbeat_at < HEARTBEAT_SECONDS:
            return
        self._heartbeat_at = now
        if now - self._inventory_at >= INVENTORY_SECONDS:
            try:
                self._inventory = inventory(self.home)
            except Exception:  # a report without it is better than none
                log.exception("could not look at the installed tools and jobs")
            self._inventory_at = now
        info = {
            "seen_at": datetime.fromtimestamp(now, tz=timezone.utc),
            "collector": __version__,
            "hostname": socket.gethostname(),
            "agents": [adapter.name for adapter in self.adapters],
            "procs": running_agents(),
            **system_load(),
            **self._inventory,
        }
        self.sink.heartbeat(self.vm, info)
        gate = Path.home()/".local/state/agent-updates"
        if (gate/"enrolled").exists():
            try:
                (gate/"heartbeat").touch()
            except OSError:
                log.warning("Unable to record update heartbeat")

    # ------------------------------------------------------------------ forever

    def run(self, interval: float = 2.0, stop=lambda: False) -> None:
        failures = 0
        while not stop():
            try:
                stats = self.poll()
                self.heartbeat()
                if failures:
                    log.info("storing works again")
                failures = 0
                if stats["events"] or stats["usage"]:
                    log.debug("stored %(events)d events, %(usage)d usage records from %(files)d files", stats)
                if stats["more"]:
                    continue  # a backlog: do not wait
            except Exception as error:  # the database being away is the normal case here
                failures += 1
                # Say it once, then only now and then: this repeats every few seconds.
                if failures == 1 or failures % 150 == 0:
                    log.warning("could not store (attempt %d): %s", failures, type(error).__name__)
                    log.debug("details", exc_info=True)
                self._sleep(min(30.0, interval * failures), stop)
                continue
            self._sleep(interval, stop)

    @staticmethod
    def _sleep(seconds: float, stop) -> None:
        end = time.monotonic() + seconds
        while not stop() and time.monotonic() < end:
            time.sleep(min(0.25, max(0.0, end - time.monotonic())))
