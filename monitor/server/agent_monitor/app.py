"""The HTTP side of the monitor: the routes the web app calls, and the web app's files.

Update commands require an authenticated session and queue local requests.
The coordinator consumes those requests on its next check.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.datastructures import MutableHeaders

from . import __version__, auth
from . import catalog
from . import status as st
from . import usage as us
from .config import Settings, is_blocked
from .db import Database
from .machines import Machines, host_facts, place
from .screens import ScreenError, Screens
from .stream import Broadcaster

log = logging.getLogger("agent_monitor")

OPEN_API_PATHS = ("/api/login", "/api/logout", "/api/me")
RECENT_HOURS = 48           # sessions this recent take part in the "is it running" estimate
TOOL_DAYS = 7               # the Tools page counts the calls of this many days
JOB_RUNS = 10               # the Jobs page shows this many runs per job
LOOPBACK = ("127.0.0.1", "::1")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                               "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
}
SESSION_FIELDS = ("_id", "vm", "agent", "session", "parent", "title", "first_prompt", "last_prompt", "last_action",
                  "last_message", "cwd", "git_branch", "model", "started_at", "last_event_at", "tokens", "subagent",
                  "client_version")
EVENT_LINE = {"body": 0, "tool.input": 0}  # projection for lists: one line per step


def _plain(value):
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    return str(value)  # ObjectId and anything else BSON brings along


class Json(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, default=_plain, ensure_ascii=False, separators=(",", ":")).encode()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(text: str | None, default: datetime) -> datetime:
    if not text:
        return default
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"'{text}' is not a time like 2026-12-16T10:00:00Z")
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def bounded(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def client_addresses(request: Request) -> tuple[str, str]:
    """(the address that connected, the address to hold responsible for login attempts)."""
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for", "")
    # `tailscale serve` connects from this machine and names the real client in a header.
    # From anywhere else the header is the client's own claim and is ignored.
    if peer in LOOPBACK and forwarded:
        return peer, forwarded.split(",")[0].strip() or peer
    return peer, peer


def is_https(request: Request) -> bool:
    peer = request.client.host if request.client else ""
    return request.url.scheme == "https" or (peer in LOOPBACK and request.headers.get("x-forwarded-proto") == "https")


class Guard:
    """Refuses the agent VMs, asks for the login on /api/, adds the security headers."""

    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        peer = request.client.host if request.client else ""
        refusal = None
        if is_blocked(peer, self.settings.blocked_networks):
            refusal = Response("The monitor is not available from the agent VMs.\n", 403, media_type="text/plain")
        elif request.url.path.startswith("/api/") and request.url.path not in OPEN_API_PATHS:
            cookie = request.cookies.get(auth.COOKIE)
            if not auth.check_session(self.settings.session_secret, self.settings.password_hash, cookie):
                refusal = Json({"error": "login required"}, status_code=401)
        if refusal is not None:
            refusal.headers.update(SECURITY_HEADERS)
            return await refusal(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


def session_view(session: dict, status: dict | None = None, **extra) -> dict:
    view = {field: session.get(field) for field in SESSION_FIELDS if field in session}
    if status is not None:
        view["status"] = status
    view.update(extra)
    return view


def create_app(settings: Settings, database: Database | None = None, screens: Screens | None = None) -> FastAPI:
    db = database or Database(settings.db_uri, settings.monitor_db, settings.agents_db)
    machines = Machines(settings.libvirt_uri)
    screens = screens or Screens(settings.libvirt_uri, settings.vm_domains, settings.screenshot_command)
    broadcaster = Broadcaster()
    limiter = auth.LoginLimiter()

    async def prepare_database() -> None:
        # MongoDB may start after this service at boot: keep trying, quietly.
        waited = False
        while True:
            try:
                await db.ensure_indexes(settings.retention_days, settings.usage_retention_days)
                if waited:
                    log.info("the database answers; indexes are in place")
                return
            except Exception as error:
                if not waited:
                    log.warning("the database is not reachable yet (%s); trying again", type(error).__name__)
                    waited = True
                await asyncio.sleep(5)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        preparing = asyncio.create_task(prepare_database())
        broadcaster.start(db.monitor, db.agents)
        yield
        preparing.cancel()
        await broadcaster.stop()
        await db.close()

    app = FastAPI(title="Agent monitor", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None, default_response_class=Json)
    app.add_middleware(Guard, settings=settings)
    app.state.settings, app.state.db, app.state.broadcaster = settings, db, broadcaster

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException):
        return Json({"error": error.detail}, status_code=error.status_code)

    @app.exception_handler(Exception)
    async def any_error(_: Request, error: Exception):
        from pymongo.errors import PyMongoError

        if isinstance(error, PyMongoError):
            return Json({"error": "the database does not answer"}, status_code=503)
        log.exception("unhandled error")
        return Json({"error": "internal error"}, status_code=500)

    # ------------------------------------------------------------------ login

    updates = Path.home()/".local/state/agent-updates"

    @app.get("/api/updates")
    async def update_status():
        file = updates/"status.json"
        return Json(json.loads(file.read_text()) if file.exists() else {"machines": {}, "history": []},
                    headers={"Cache-Control": "no-store"})

    @app.post("/api/updates/{machine}/{action}")
    async def update_action(request: Request, machine: str, action: str):
        if request.headers.get("x-update-action") != "1":
            raise HTTPException(403, "Missing action header")
        if machine not in ("laptop", "agent-vm1", "agent-vm2") or action not in ("pause", "retry", "rollback"):
            raise HTTPException(400, "Unknown update action")
        if not (updates/"status.json").exists():
            raise HTTPException(409, "Coordinator unavailable")
        path = updates/("command-"+machine)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(action)
        tmp.replace(path)
        return Json({"queued": True})

    @app.get("/api/me")
    async def me(request: Request):
        ok = auth.check_session(settings.session_secret, settings.password_hash, request.cookies.get(auth.COOKIE))
        return {"authenticated": ok, "version": __version__}

    @app.post("/api/login")
    async def login(request: Request):
        _, address = client_addresses(request)
        wait = limiter.retry_after(address)
        if wait:
            return Json({"error": "too many wrong attempts", "retry_after": wait}, status_code=429,
                        headers={"Retry-After": str(wait)})
        try:
            body = await request.json()
            password = body.get("password") if isinstance(body, dict) else None
        except ValueError:
            password = None
        if not isinstance(password, str) or not password or len(password) > 1024:
            raise HTTPException(400, "send {\"password\": \"...\"} as JSON")
        # scrypt is slow on purpose; keep it off the event loop.
        if not await asyncio.to_thread(auth.verify_password, password, settings.password_hash):
            limiter.failed(address)
            log.warning("wrong password from %s", address)
            raise HTTPException(401, "wrong password")
        limiter.succeeded(address)
        response = Json({"authenticated": True})
        response.set_cookie(auth.COOKIE, auth.make_session(settings.session_secret, settings.password_hash),
                            max_age=auth.SESSION_SECONDS, httponly=True, samesite="lax", secure=is_https(request),
                            path="/")
        return response

    @app.post("/api/logout")
    async def logout():
        response = Json({"authenticated": False})
        response.delete_cookie(auth.COOKIE, path="/")
        return response

    # ------------------------------------------------------------------ shared lookups

    async def status_context(now: datetime) -> tuple[dict, dict, dict]:
        """(VM documents by name, whether each VM is online, which recent sessions still run)."""
        vms = {vm["_id"]: vm for vm in await db.vms.find().to_list(500)}
        online = {name: st.vm_online(vm, now) for name, vm in vms.items()}
        recent = await db.sessions.find(
            {"last_event_at": {"$gte": now - timedelta(hours=RECENT_HOURS)}},
            {"vm": 1, "agent": 1, "parent": 1, "cwd": 1, "last_event_at": 1}).to_list(5000)
        alive: dict = {}
        for name, vm in vms.items():
            mine = [s for s in recent if s.get("vm") == name]
            alive.update(st.alive_sessions(mine, vm.get("procs") if online[name] else None))
        return vms, online, alive

    def status_of(session: dict, now: datetime, online: dict, alive: dict) -> dict:
        vm_is_online = online.get(session.get("vm"), False)
        # A session too old for the estimate cannot be one of the running ones.
        is_alive = alive.get(session["_id"], False if vm_is_online else None)
        return st.session_status(session, now, is_alive, vm_is_online)

    async def titles(session_ids) -> dict:
        ids = [sid for sid in set(session_ids) if sid]
        if not ids:
            return {}
        found = await db.sessions.find({"_id": {"$in": ids}},
                                       {"title": 1, "first_prompt": 1, "last_prompt": 1, "parent": 1}).to_list(len(ids))
        return {s["_id"]: {"title": s.get("title") or s.get("first_prompt") or s.get("last_prompt"),
                           "parent": s.get("parent")} for s in found}

    # ------------------------------------------------------------------ overview

    @app.get("/api/overview")
    async def overview():
        now = utcnow()
        vms, online, alive = await status_context(now)
        sessions = await db.sessions.find(
            {"last_event_at": {"$gte": now - timedelta(hours=RECENT_HOURS)}}).sort("last_event_at", -1).to_list(5000)

        # Tokens of the last hour per VM and agent, in twelve 5-minute steps.
        spark_starts = us.bucket_starts(now - timedelta(minutes=55), now, "5m", us.zone("UTC"))
        cursor = await db.usage.aggregate([
            {"$match": {"ts": {"$gte": spark_starts[0]}}},
            {"$group": {"_id": {"vm": "$vm", "agent": "$agent",
                                "t": {"$dateTrunc": {"date": "$ts", "unit": "minute", "binSize": 5}}},
                        "tokens": {"$sum": {"$add": ["$input", "$output", "$cache_write"]}}}}])
        sparks: dict = {}
        for row in await cursor.to_list(5000):
            moment = row["_id"]["t"]
            moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
            sparks.setdefault((row["_id"]["vm"], row["_id"]["agent"]), {})[moment] = row["tokens"]

        result = []
        for name in sorted(vms):
            vm, mine = vms[name], [s for s in sessions if s.get("vm") == name]
            procs = vm.get("procs") or []
            collected = vm.get("agents") or []
            names = list(dict.fromkeys([*collected, *(s.get("agent") for s in mine), *(p.get("agent") for p in procs)]))
            agents = []
            for agent in names:
                rows = []
                for session in (s for s in mine if s.get("agent") == agent and not s.get("parent")):
                    children = [status_of(c, now, online, alive)["state"] for c in mine if c.get("parent") == session["_id"]]
                    rows.append(session_view(session, status_of(session, now, online, alive), subagents=len(children),
                                             subagents_active=sum(state in ("working", "blocked") for state in children)))
                # What is going on now; if nothing is, the latest session.
                current = [row for row in rows if row["status"]["state"] not in ("ended", "offline")][:4] or rows[:1]
                points = sparks.get((name, agent), {})
                agents.append({"agent": agent, "running": sum(p.get("agent") == agent for p in procs),
                               "collected": agent in collected, "sessions": current,
                               "spark": [points.get(start, 0) for start in spark_starts]})
            result.append({"vm": name, "online": online[name], "seen_at": vm.get("seen_at"),
                           "collector": vm.get("collector"), "load": vm.get("load"), "mem": vm.get("mem"),
                           "limits": vm.get("limits") or {}, "agents": agents})
        return {"now": now, "live": broadcaster.following, "vms": result}

    # ------------------------------------------------------------------ machines

    @app.get("/api/machines")
    async def machines_list():
        """The host, its VMs, and what the shared MongoDB on it holds."""
        reporting = [vm["_id"] for vm in await db.vms.find({}, {"_id": 1}).to_list(500)]
        domains, problem = await machines.domains()
        databases = []
        for database in (db.agents, db.monitor):
            names = sorted(name for name in await database.list_collection_names() if not name.startswith("system."))
            counts = await asyncio.gather(*(database[name].estimated_document_count() for name in names))
            databases.append({"name": database.name,
                              "collections": [{"name": n, "count": c} for n, c in zip(names, counts)]})
        return {"now": utcnow(), "host": await asyncio.to_thread(host_facts), "problem": problem,
                "vms": place(reporting, domains, settings.vm_domains),
                "mongodb": (await db.client.server_info()).get("version"), "databases": databases}

    # ------------------------------------------------------------------ sessions

    @app.get("/api/sessions")
    async def sessions_list(vm: str = "", agent: str = "", state: str = "", q: str = "", parent: str = "",
                            limit: int = 100, before: str = ""):
        now = utcnow()
        query: dict = {"parent": parent} if parent else {"parent": None}
        if vm:
            query["vm"] = vm
        if agent:
            query["agent"] = agent
        if q:
            pattern = {"$regex": re.escape(q), "$options": "i"}
            query["$or"] = [{field: pattern} for field in ("title", "first_prompt", "last_prompt", "cwd")]
        if before:
            query["last_event_at"] = {"$lt": parse_time(before, now)}
        limit = bounded(limit, 1, 500)
        found = await db.sessions.find(query).sort("last_event_at", -1).limit(limit).to_list(limit)
        _, online, alive = await status_context(now)
        counts = {}
        if found and not parent:
            cursor = await db.sessions.aggregate([{"$match": {"parent": {"$in": [s["_id"] for s in found]}}},
                                                  {"$group": {"_id": "$parent", "n": {"$sum": 1}}}])
            counts = {row["_id"]: row["n"] for row in await cursor.to_list(limit)}
        rows = [session_view(s, status_of(s, now, online, alive), subagents=counts.get(s["_id"], 0)) for s in found]
        if state:
            wanted = set(state.split(","))
            rows = [row for row in rows if row["status"]["state"] in wanted]
        # `next` is where the next page starts. With a filter by state the rows can be
        # fewer than the sessions looked at, so the last row is not that place.
        return {"now": now, "sessions": rows, "more": len(found) == limit,
                "next": found[-1].get("last_event_at") if found else None}

    @app.get("/api/sessions/{session_id}")
    async def session_detail(session_id: str):
        now = utcnow()
        session = await db.sessions.find_one({"_id": session_id})
        if not session:
            raise HTTPException(404, "no such session")
        _, online, alive = await status_context(now)
        children = await db.sessions.find({"parent": session_id}).sort("started_at", 1).to_list(1000)
        parent = await db.sessions.find_one({"_id": session["parent"]}) if session.get("parent") else None
        return {
            "now": now,
            "session": session_view(session, status_of(session, now, online, alive),
                                    turn_open=session.get("turn_open"), pending_tool=session.get("pending_tool")),
            "parent": session_view(parent) if parent else None,
            "subagents": [session_view(c, status_of(c, now, online, alive)) for c in children],
        }

    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, after: int | None = None, before: int | None = None, limit: int = 300):
        """The steps of one session in order. Without `after`, the newest `limit` of them."""
        limit = bounded(limit, 1, 1000)
        query: dict = {"session": session_id}
        if after is not None:
            query["seq"] = {"$gt": after}
            found = await db.events.find(query).sort("seq", 1).limit(limit).to_list(limit)
            return {"events": found, "more_before": False, "more_after": len(found) == limit}
        if before is not None:
            query["seq"] = {"$lt": before}
        found = await db.events.find(query).sort("seq", -1).limit(limit).to_list(limit)
        found.reverse()
        return {"events": found, "more_before": len(found) == limit, "more_after": False}

    # ------------------------------------------------------------------ feed

    @app.get("/api/events")
    async def events_feed(vm: str = "", agent: str = "", kind: str = "", before: str = "", limit: int = 200):
        """The latest steps of all agents, newest first, one line each."""
        now = utcnow()
        query: dict = {}
        if vm:
            query["vm"] = vm
        if agent:
            query["agent"] = agent
        if kind:
            query["kind"] = {"$in": kind.split(",")}
        if before:
            query["ts"] = {"$lt": parse_time(before, now)}
        limit = bounded(limit, 1, 500)
        found = await db.events.find(query, EVENT_LINE).sort("ts", -1).limit(limit).to_list(limit)
        return {"events": found, "sessions": await titles(e.get("session") for e in found), "more": len(found) == limit}

    # ------------------------------------------------------------------ usage

    @app.get("/api/usage")
    async def usage_chart(request: Request, bucket: str = "", group: str = "agent", tz: str = "UTC",
                          vm: str = "", agent: str = ""):
        now = utcnow()
        end = parse_time(request.query_params.get("to"), now)
        start = parse_time(request.query_params.get("from"), end - timedelta(hours=24))
        zone = us.zone(tz)
        match = {key: value for key, value in (("vm", vm), ("agent", agent)) if value}
        try:
            bucket = bucket or us.auto_bucket(start, end)
            starts = us.bucket_starts(start, end, bucket, zone)
            stages = us.pipeline(starts[0], end, bucket, group, zone.key, match)
        except us.UsageError as error:
            raise HTTPException(400, str(error))
        cursor = await db.usage.aggregate(stages)
        data = us.shape(await cursor.to_list(us.MAX_BUCKETS * 200), starts, group)
        labels = await titles(s["key"] for s in data["series"]) if group == "session" else {}
        return {"from": starts[0], "to": end, "bucket": bucket, "group": group, "labels": labels, **data}

    @app.get("/api/usage/sessions")
    async def usage_sessions(request: Request, vm: str = "", agent: str = "", limit: int = 20):
        """The sessions that used the most tokens in a time range: what made a spike."""
        now = utcnow()
        end = parse_time(request.query_params.get("to"), now)
        start = parse_time(request.query_params.get("from"), end - timedelta(hours=1))
        match = {"ts": {"$gte": start, "$lt": end}, **{k: v for k, v in (("vm", vm), ("agent", agent)) if v}}
        limit = bounded(limit, 1, 100)
        cursor = await db.usage.aggregate([
            {"$match": match},
            {"$group": {"_id": "$session", "vm": {"$first": "$vm"}, "agent": {"$first": "$agent"},
                        **{field: {"$sum": f"${field}"} for field in us.TOKEN_FIELDS}, "requests": {"$sum": 1}}},
            {"$addFields": {"fresh": {"$add": ["$input", "$output", "$cache_write"]}}},
            {"$sort": {"fresh": -1}}, {"$limit": limit}])
        rows = await cursor.to_list(limit)
        return {"from": start, "to": end, "sessions": rows, "labels": await titles(row["_id"] for row in rows)}

    # ------------------------------------------------------------------ the agents' own records

    @app.get("/api/worklog")
    async def worklog(q: str = "", vm: str = "", agent: str = "", before: str = "", limit: int = 200):
        now = utcnow()
        query: dict = {}
        if vm:
            query["vm"] = vm
        if agent:
            query["agent"] = agent
        if q:
            pattern = {"$regex": re.escape(q), "$options": "i"}
            query["$or"] = [{field: pattern} for field in ("summary", "project", "agent", "vm")]
        if before:
            query["ts"] = {"$lt": parse_time(before, now)}
        limit = bounded(limit, 1, 1000)
        found = await db.worklog.find(query).sort("ts", -1).limit(limit).to_list(limit)
        # Json, not a plain dict: the agents' documents hold ObjectIds, which FastAPI cannot encode.
        return Json({"entries": found, "more": len(found) == limit})

    @app.get("/api/claims")
    async def claims(q: str = "", limit: int = 500):
        query: dict = {}
        if q:
            pattern = {"$regex": re.escape(q), "$options": "i"}
            query["$or"] = [{field: pattern} for field in ("_id", "agent", "vm")]
        limit = bounded(limit, 1, 1000)
        found = await db.claims.find(query).sort("ts", -1).limit(limit).to_list(limit)
        return Json({"claims": found, "more": len(found) == limit})

    # ------------------------------------------------------------------ tools and jobs

    def read_catalog(reader) -> tuple[list[dict], str | None]:
        try:
            return reader(settings.repo_dir), None
        except catalog.CatalogError as error:
            return [], str(error)

    @app.get("/api/tools")
    async def tools_list():
        """The catalog's tools: where they are installed, and how much the agents use them."""
        now = utcnow()
        since = now - timedelta(days=TOOL_DAYS)
        entries, problem = read_catalog(catalog.tools)
        vms = {vm["_id"]: vm for vm in await db.vms.find({}, {"tools": 1, "seen_at": 1}).to_list(500)}
        result = []
        for tool in entries:
            calls = {"kind": "tool_call", "ts": {"$gte": since}, **catalog.call_filter(tool)}
            cursor = await db.events.aggregate([
                {"$match": calls},
                {"$group": {"_id": {"vm": "$vm", "agent": "$agent"}, "calls": {"$sum": 1}, "last": {"$max": "$ts"}}},
                {"$sort": {"calls": -1}}])
            usage = [{"vm": row["_id"]["vm"], "agent": row["_id"]["agent"], "calls": row["calls"], "last": row["last"]}
                     for row in await cursor.to_list(500)]
            recent = await db.events.find(calls, {"ts": 1, "vm": 1, "agent": 1, "session": 1, "summary": 1,
                                                  "tool.name": 1}).sort("ts", -1).limit(8).to_list(8)
            installed = {name: catalog.installed_on(tool, vm.get("tools") or {}) for name, vm in sorted(vms.items())}
            result.append({**tool, "installed": installed, "usage": usage, "recent": recent,
                           "calls": sum(row["calls"] for row in usage),
                           "last_used": max((row["last"] for row in usage), default=None)})
        # Tools a VM has that the catalog does not list: added by hand, or left over.
        listed = {tool["name"] for tool in entries}
        unlisted: dict = {}
        for name, vm in sorted(vms.items()):
            for agent, names in (vm.get("tools") or {}).items():
                if agent == "commands":
                    continue
                for tool in names or []:
                    if tool not in listed:
                        unlisted.setdefault(tool, {}).setdefault(name, []).append(agent)
        return {"now": now, "since": since, "problem": problem, "tools": result,
                "unlisted": [{"name": name, "installed": where} for name, where in sorted(unlisted.items())],
                "reporting": sorted(name for name, vm in vms.items() if "tools" in vm)}

    @app.get("/api/jobs")
    async def jobs_list():
        """The catalog's jobs: which VMs run them, when, and their last runs."""
        now = utcnow()
        entries, problem = read_catalog(catalog.jobs)
        vms, online, alive = await status_context(now)
        result = []
        for job in entries:
            where = []
            for name in sorted(vms):
                found = next((j for j in vms[name].get("jobs") or [] if j.get("name") == job["name"]), None)
                if found:
                    where.append({**found, "vm": name, "online": online[name]})
            runs = await db.sessions.find({"cwd": catalog.job_cwd(job["name"]), "parent": None}) \
                .sort("last_event_at", -1).limit(JOB_RUNS).to_list(JOB_RUNS)
            result.append({**job, "vms": where, "runs": [session_view(s, status_of(s, now, online, alive)) for s in runs]})
        listed = {job["name"] for job in entries}
        unlisted = sorted({(j.get("name"), name) for name, vm in vms.items() for j in vm.get("jobs") or []
                           if j.get("name") not in listed})
        return {"now": now, "problem": problem, "jobs": result,
                "unlisted": [{"name": job, "vm": vm} for job, vm in unlisted],
                "reporting": sorted(name for name, vm in vms.items() if "jobs" in vm)}

    # ------------------------------------------------------------------ screens, stream

    @app.get("/api/vms/{vm}/screen.jpg")
    async def screen(vm: str, w: int = 960, q: int = 80):
        # Only VMs a collector reports from: the name goes to virsh as a domain name.
        if not await db.vms.find_one({"_id": vm}, {"_id": 1}) and vm not in settings.vm_domains:
            raise HTTPException(404, "no such VM")
        try:
            data = await screens.jpeg(vm, w, q)
        except ScreenError as error:
            return Json({"error": str(error)}, status_code=503, headers={"Cache-Control": "no-store"})
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/stream")
    async def stream():
        async def messages():
            queue = broadcaster.subscribe()
            try:
                yield Broadcaster.encode({"type": "hello", "live": broadcaster.following})
                while True:
                    try:
                        message = await asyncio.wait_for(queue.get(), 15)
                    except asyncio.TimeoutError:
                        yield b": keep-alive\n\n"  # keeps proxies from closing a quiet connection
                        continue
                    yield Broadcaster.encode(message)
            finally:
                broadcaster.unsubscribe(queue)

        return StreamingResponse(messages(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/api/{rest:path}")
    async def unknown_api(rest: str):
        raise HTTPException(404, f"no such route: /api/{rest}")

    # ------------------------------------------------------------------ the web app's files

    @app.get("/{path:path}", include_in_schema=False)
    async def web(path: str):
        root = settings.web_dir.resolve()
        target = (root / path).resolve()
        if path and target.is_file() and root in target.parents:
            # Vite names the files under assets/ after their content, so they never change.
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(target, headers={"Cache-Control": cache})
        index = root / "index.html"
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return Response("The web app has not been built yet. Run setup-host-monitor.sh on the host.\n",
                        503, media_type="text/plain")

    return app
