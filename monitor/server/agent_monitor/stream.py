"""Live updates: MongoDB change streams in, server-sent events out.

The collectors write into MongoDB. This follows those writes (which needs the replica
set that setup-host-db.sh configures) and hands every browser a short note about what
changed. The notes carry little: the web app fetches what it shows through the normal
routes, so a missed note costs a moment of staleness and nothing else.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

log = logging.getLogger("agent_monitor.stream")

QUEUE_SIZE = 500
RETRY_SECONDS = 3.0


def _plain(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class Broadcaster:
    def __init__(self):
        self._subscribers: set[asyncio.Queue] = set()
        self._tasks: list[asyncio.Task] = []
        self.following = False

    # ------------------------------------------------------------------ browsers

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def publish(self, message: dict) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                # A browser that does not keep up loses its backlog and is told to
                # fetch everything again.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"type": "resync"})
            else:
                queue.put_nowait(message)

    @staticmethod
    def encode(message: dict) -> bytes:
        return f"data: {json.dumps(message, default=_plain, ensure_ascii=False)}\n\n".encode()

    # ------------------------------------------------------------------ database

    def start(self, monitor_db, agents_db) -> None:
        self._tasks = [
            asyncio.create_task(self._follow(monitor_db, None, self._monitor_change)),
            asyncio.create_task(self._follow(agents_db, [{"$match": {"ns.coll": {"$in": ["worklog", "claims"]}}}],
                                             self._agents_change)),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _follow(self, database, pipeline, handle) -> None:
        warned = False
        while True:
            try:
                async with await database.watch(pipeline or [], max_await_time_ms=1000) as changes:
                    self.following = True
                    if warned:
                        log.info("following changes in %s again", database.name)
                        warned = False
                    async for change in changes:
                        handle(change)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # the database restarting, or no replica set
                self.following = False
                if not warned:
                    log.warning("cannot follow changes in %s (%s); pages still refresh on a timer",
                                database.name, type(error).__name__)
                    warned = True
                await asyncio.sleep(RETRY_SECONDS)

    def _monitor_change(self, change: dict) -> None:
        collection = change.get("ns", {}).get("coll")
        key = change.get("documentKey", {}).get("_id")
        if collection == "events" and change.get("operationType") == "insert":
            doc = change.get("fullDocument") or {}
            # The body stays out: the feed shows one line per step.
            self.publish({"type": "event", "event": {
                "_id": key, **{k: doc.get(k) for k in ("vm", "agent", "session", "ts", "seq", "kind", "summary")},
                "tool": {"name": (doc.get("tool") or {}).get("name")} if doc.get("tool") else None}})
        elif collection == "sessions":
            self.publish({"type": "session", "id": key})
        elif collection == "vms":
            self.publish({"type": "vm", "id": key})
        elif collection == "usage":
            self.publish({"type": "usage"})

    def _agents_change(self, change: dict) -> None:
        self.publish({"type": change.get("ns", {}).get("coll")})
