"""Token usage over time: the time buckets and the database query for the chart.

The collectors store one document per model request. The chart wants sums per time
bucket and per series (agent, VM, model or session), with every bucket present, also
the empty ones: a spike is only visible next to the quiet time around it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")

# name: (unit for MongoDB's $dateTrunc, how many of it)
BUCKETS = {"1m": ("minute", 1), "5m": ("minute", 5), "15m": ("minute", 15), "1h": ("hour", 1), "1d": ("day", 1)}
_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
GROUPS = {"agent": "$agent", "vm": "$vm", "model": "$model", "session": "$session", "none": None}
MAX_BUCKETS = 750
MAX_SERIES = 12


class UsageError(ValueError):
    pass


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name) if name else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def auto_bucket(start: datetime, end: datetime) -> str:
    """The finest bucket that keeps the chart at about a hundred points or fewer."""
    seconds = max(1.0, (end - start).total_seconds())
    for name in ("1m", "5m", "15m", "1h", "1d"):
        if seconds / _SECONDS[name] <= 120:
            return name
    return "1d"


def floor_bucket(moment: datetime, bucket: str, tz: ZoneInfo) -> datetime:
    """The start of the bucket that contains moment. Buckets align to local wall time."""
    unit, size = BUCKETS[bucket]
    local = moment.astimezone(tz)
    if unit == "day":
        local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    elif unit == "hour":
        local = local.replace(minute=0, second=0, microsecond=0)
    else:
        local = local.replace(minute=local.minute - local.minute % size, second=0, microsecond=0)
    return local.astimezone(timezone.utc)


def bucket_starts(start: datetime, end: datetime, bucket: str, tz: ZoneInfo) -> list[datetime]:
    """Every bucket start from the one containing start up to (not including) end."""
    if bucket not in BUCKETS:
        raise UsageError(f"unknown bucket '{bucket}'")
    if end <= start:
        raise UsageError("'to' must be after 'from'")
    unit, _ = BUCKETS[bucket]
    starts, current = [], floor_bucket(start, bucket, tz)
    while current < end:
        starts.append(current)
        if len(starts) > MAX_BUCKETS:
            raise UsageError("too many buckets for this range; choose a coarser bucket")
        if unit == "day":
            # The next local midnight: a day is 23 or 25 hours long when the clocks change.
            local = current.astimezone(tz) + timedelta(days=1, hours=2)
            current = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        else:
            current += timedelta(seconds=_SECONDS[bucket])
    return starts


def pipeline(start: datetime, end: datetime, bucket: str, group: str, tz_name: str, match: dict | None = None) -> list:
    """The aggregation over the `usage` collection."""
    if bucket not in BUCKETS:
        raise UsageError(f"unknown bucket '{bucket}'")
    if group not in GROUPS:
        raise UsageError(f"unknown grouping '{group}'")
    unit, size = BUCKETS[bucket]
    return [
        {"$match": {"ts": {"$gte": start, "$lt": end}, **(match or {})}},
        {"$group": {
            "_id": {"t": {"$dateTrunc": {"date": "$ts", "unit": unit, "binSize": size, "timezone": tz_name}},
                    "k": GROUPS[group]},
            **{field: {"$sum": f"${field}"} for field in TOKEN_FIELDS},
            "requests": {"$sum": 1},
        }},
    ]


def shape(rows: list[dict], starts: list[datetime], group: str) -> dict:
    """Chart data from the aggregation's rows, with every bucket present.

    Returns {"series": [{"key", totals...}], "points": [{"t", "values": {key: {...}}}]}.
    Series are ordered by their total, largest first. Beyond MAX_SERIES the rest is
    summed into "other", so the chart never has more colors than can be told apart.
    """
    totals: dict[str, dict] = {}
    cells: dict[datetime, dict[str, dict]] = {}
    for row in rows:
        key = row["_id"].get("k")
        key = "all" if group == "none" else str(key) if key is not None else "unknown"
        moment = row["_id"]["t"]
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        values = {field: int(row.get(field) or 0) for field in TOKEN_FIELDS}
        values["requests"] = int(row.get("requests") or 0)
        cells.setdefault(moment, {})[key] = values
        total = totals.setdefault(key, dict.fromkeys((*TOKEN_FIELDS, "requests"), 0))
        for field, value in values.items():
            total[field] += value

    def weight(key: str) -> int:
        return totals[key]["input"] + totals[key]["output"] + totals[key]["cache_write"]

    ordered = sorted(totals, key=lambda key: (-weight(key), key))
    kept, folded = ordered[:MAX_SERIES], set(ordered[MAX_SERIES:])
    if folded:
        other = dict.fromkeys((*TOKEN_FIELDS, "requests"), 0)
        for key in folded:
            for field, value in totals[key].items():
                other[field] += value
        totals["other"] = other
        kept.append("other")

    points = []
    for start in starts:
        merged: dict[str, dict] = {}
        for key, cell in cells.get(start, {}).items():
            target = "other" if key in folded else key
            if target in merged:
                for field, value in cell.items():
                    merged[target][field] += value
            else:
                merged[target] = dict(cell)
        points.append({"t": start, "values": merged})
    return {"series": [{"key": key, **totals[key]} for key in kept], "points": points}
