"""Aggregate valid samples independently by level and boot."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject
from agent_ops.ops_telemetry import OPERATIONS, SOURCES

if TYPE_CHECKING:
    from collections.abc import Iterable


def _number(value: object) -> int:
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError
    return value


def _peak(edges: list[tuple[int, int]]) -> int:
    current = peak = 0
    for _, delta in sorted(edges):
        current += delta
        peak = max(current, peak)
    return peak


def _decode_frame(raw: bytes) -> tuple[JsonObject, str, str, str]:
    if len(raw) > 1024 or not raw.endswith(b"\n"):
        raise ValueError
    row: object = json.loads(raw, object_pairs_hook=JsonObject)
    if not isinstance(row, JsonObject) or _number(row["v"]) != 1:
        raise ValueError
    kind, op, boot = row["kind"], row["op"], row["boot_id"]
    if (
        not isinstance(kind, str)
        or not isinstance(op, str)
        or op not in OPERATIONS.get(kind, set())
        or not isinstance(boot, str)
        or not re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot)
    ):
        raise ValueError
    return row, kind, op, boot


def _validate_frame(row: JsonObject) -> None:
    if (
        row["source"] not in SOURCES
        or row["status"] not in ("ok", "error")
        or row["division"] != "unknown"
        or not re.fullmatch("[a-f0-9]{16}", str(row["invocation"]))
    ):
        raise ValueError
    _ = _number(row["start_ns"])
    if row["exit_code"] is not None and _number(row["exit_code"]) > 255:
        raise ValueError


def report(frames: Iterable[bytes]) -> JsonObject:
    times: dict[str, list[int]] = defaultdict(list)
    edges: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    cpu: dict[str, int] = defaultdict(int)
    errors: dict[str, int] = defaultdict(int)
    rss: dict[str, int] = {}
    rejected = 0
    for raw in frames:
        if raw == b"\n":
            continue
        try:
            row, kind, op, boot = _decode_frame(raw)
            _validate_frame(row)
            start, elapsed = _number(row["start_mono_ns"]), _number(row["elapsed_ns"])
            total = _number(row["user_us"]) + _number(row["sys_us"])
            key = f"{kind}/{op}/{row['source']}"
            if row["peak_rss_kib"] is not None:
                rss[key] = max(rss.get(key, 0), _number(row["peak_rss_kib"]))
            times[key].append(elapsed)
            errors[key] += int(row["status"] == "error")
            cpu[key] += total
            if elapsed:
                edges[kind, boot].extend(((start, 1), (start + elapsed, -1)))
        except (ValueError, KeyError, TypeError, RecursionError):
            rejected += 1
    groups = JsonObject()
    for key, values in times.items():
        values.sort()
        n = len(values)
        groups[key] = {
            "count": n,
            "errors": errors[key],
            "p50_ns": values[(n - 1) // 2],
            "p95_ns": values[math.ceil(0.95 * n) - 1],
            "cpu_us": cpu[key],
            "peak_rss_kib": rss.get(key),
        }
    return JsonObject(
        window="entry-to-exit",
        cpu="self",
        rejected=rejected,
        groups=groups,
        ranked_by_cpu=sorted(cpu, key=lambda key: (-cpu[key], key)),
        peak_overlap={
            kind: max((_peak(e) for (k, _), e in edges.items() if k == kind), default=0)
            for kind in OPERATIONS
        },
    )
