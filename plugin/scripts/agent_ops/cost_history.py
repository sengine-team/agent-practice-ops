"""Stream numeric tick costs into 30 UTC daily summaries. Never retain journal text."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.tick_cost import tick_fields

if TYPE_CHECKING:
    from collections.abc import Iterable

from agent_ops.cost_journal import journal as journal
from agent_ops.cost_journal import parse_journal_event as _tick_fields

_SUM = ("count", "failures", "cpu_ms", "elapsed_ms")
_PEAK = ("max_rss_kib", "service_high_bytes", "sampled_bytes")


def _object(value: object) -> JsonObject:
    if not isinstance(value, JsonObject):
        raise ValueError("invalid cost summary")
    return value


def _merge(bucket: JsonObject, step: str, row: JsonObject) -> None:
    total = _object(bucket.setdefault(step, JsonObject()))
    for key in _SUM:
        total[key] = int(str(total.get(key, 0))) + int(str(row[key]))
    for key in _PEAK:
        if key in row and int(str(row[key])) > int(str(total.get(key, -1))):
            total[key] = row[key]
            if key == "sampled_bytes":
                total.update(anon_bytes=row["anon_bytes"], file_bytes=row["file_bytes"])


def _add(bucket: JsonObject, line: str) -> bool:
    fields = tick_fields(line.encode())
    if fields is None:
        return False
    step = fields[1].decode("ascii")
    row = JsonObject(
        count=1,
        failures=int(fields[2] != b"exit" or int(fields[3]) != 0),
        elapsed_ms=int(fields[4]),
        cpu_ms=int(fields[5]),
        max_rss_kib=int(fields[6]),
    )
    if fields[7] is not None:
        if int(fields[8]) > int(fields[7]):
            row["service_high_bytes"] = int(fields[8])
        row.update(
            sampled_bytes=int(fields[9]),
            anon_bytes=int(fields[10]),
            file_bytes=int(fields[11]),
        )
    _merge(bucket, step, row)
    return True


def _checkpoint(
    previous: bytes, start: datetime, end: int
) -> tuple[JsonObject, int, set[str], int]:
    earliest = int(start.timestamp()) * 1000000
    state = _object(loads_object(previous.decode())) if previous else JsonObject()
    days = _object(state.get("days", JsonObject()))
    high = int(str(state.get("through_us", 0)))
    keys = state.get("boundary", [])
    if not is_list(keys) or state.get("version", 1) != 1:
        raise ValueError("invalid cost checkpoint")
    if high > end:
        raise ValueError("tick checkpoint is ahead of local clock")
    boundary = {str(k) for k in keys}
    oldest = start.date().isoformat()
    days = JsonObject({k: v for k, v in days.items() if k >= oldest})
    if high < earliest:
        high = earliest
        boundary.clear()
    rejected = int(str(state.get("rejected", 0)))
    return days, high, boundary, rejected


def _new_cursor(boundary: set[str], key: str) -> bool:
    if key in boundary:
        return False
    if len(boundary) >= 1024:
        raise ValueError("oversized tick checkpoint")
    boundary.add(key)
    return True


def update(
    previous: bytes, now: datetime, lines: Iterable[bytes] | None = None
) -> JsonObject:
    today = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=29)
    end = int(now.timestamp() * 1000000)
    days, high, boundary, rejected = _checkpoint(previous, start, end)
    for raw in journal(high) if lines is None else lines:
        tick = _tick_fields(raw)
        if tick is None:
            rejected += 1
            continue
        ts, cursor, message = tick
        if ts < high or not message.startswith("agent_ops_tick "):
            continue
        if ts > end:
            rejected += 1
            continue
        key = hashlib.sha256(cursor.encode()).hexdigest()
        if ts > high:
            boundary.clear()
            high = ts
        if not _new_cursor(boundary, key):
            continue
        day = datetime.fromtimestamp(ts // 1000000, UTC).date().isoformat()
        if not _add(_object(days.setdefault(day, JsonObject())), message):
            rejected += 1
    return JsonObject(
        version=1,
        days=days,
        through_us=high,
        boundary=sorted(boundary),
        rejected=rejected,
    )


def ranked(snapshot: JsonObject) -> JsonObject:
    totals = JsonObject()
    days = _object(snapshot["days"])
    for day in days.values():
        for step, row in _object(day).items():
            _merge(totals, step, _object(row))

    def order(field: str) -> list[str]:
        return sorted(
            totals, key=lambda k: (-int(str(_object(totals[k]).get(field, 0))), k)
        )

    return JsonObject(
        days=days,
        through_us=snapshot["through_us"],
        rejected=snapshot["rejected"],
        totals=totals,
        cpu_rank=order("cpu_ms"),
        rss_rank=order("max_rss_kib"),
        sampled_memory_rank=[
            s for s in order("sampled_bytes") if "sampled_bytes" in _object(totals[s])
        ],
    )
