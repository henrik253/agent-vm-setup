"""The server's connection to MongoDB and the indexes it needs.

Two databases on the host's MongoDB: `agents_monitor`, which the collectors in the VMs
fill, and `agents`, the agents' own shared database, of which the monitor only reads the
work log and the claims.
"""

from __future__ import annotations

import logging

log = logging.getLogger("agent_monitor.db")

_OPTIONS_CONFLICT = (85, 86)  # IndexOptionsConflict, IndexKeySpecsConflict


class Database:
    def __init__(self, uri: str, monitor_db: str = "agents_monitor", agents_db: str = "agents"):
        from pymongo import AsyncMongoClient

        self.client = AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=5000, appname="agent-monitor")
        self.monitor = self.client[monitor_db]
        self.agents = self.client[agents_db]
        self.sessions = self.monitor["sessions"]
        self.events = self.monitor["events"]
        self.usage = self.monitor["usage"]
        self.vms = self.monitor["vms"]
        self.worklog = self.agents["worklog"]
        self.claims = self.agents["claims"]

    async def ping(self) -> bool:
        try:
            await self.client.admin.command("ping")
            return True
        except Exception:
            return False

    async def _expiring_index(self, collection, days: int) -> None:
        """An index on `ts` that also deletes documents older than `days`."""
        from pymongo.errors import OperationFailure

        seconds = days * 86400
        try:
            await collection.create_index([("ts", 1)], expireAfterSeconds=seconds, name="ts_ttl")
        except OperationFailure as error:
            if error.code not in _OPTIONS_CONFLICT:
                raise
            # It exists with another retention: change it in place.
            await self.monitor.command("collMod", collection.name,
                                       index={"keyPattern": {"ts": 1}, "expireAfterSeconds": seconds})

    async def ensure_indexes(self, retention_days: int, usage_retention_days: int) -> None:
        await self._expiring_index(self.events, retention_days)
        await self._expiring_index(self.usage, usage_retention_days)
        await self.events.create_index([("session", 1), ("seq", 1)])
        await self.usage.create_index([("session", 1)])
        await self.sessions.create_index([("last_event_at", -1)])
        await self.sessions.create_index([("vm", 1), ("last_event_at", -1)])
        await self.sessions.create_index([("parent", 1)])

    async def close(self) -> None:
        await self.client.close()
