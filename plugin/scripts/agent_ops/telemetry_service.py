"""Summarize exported service accounting without querying the running manager."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def _number(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def _delta(start: object, end: object) -> int | None:
    before, after = _number(start), _number(end)
    if before is None or after is None or after < before:
        return None
    return after - before


def _pressure(row: JsonObject) -> JsonObject:
    start, end = row.get("before"), row.get("after")
    result = JsonObject()
    if (
        not isinstance(start, JsonObject)
        or not isinstance(end, JsonObject)
        or not start.get("boot_id")
        or start["boot_id"] != end.get("boot_id")
    ):
        return result
    for scope in ("host", "cgroup"):
        same = scope == "host" or (
            start.get("cgroup_lifetime")
            and start["cgroup_lifetime"] == end.get("cgroup_lifetime")
        )
        for resource in ("cpu", "memory", "io"):
            for level in ("some", "full"):
                key = f"{scope}_{resource}_{level}_us"
                result[key] = _delta(start.get(key), end.get(key)) if same else None
    return result


_INVOCATION = re.compile("[0-9a-f]{32}")
_RESULTS = (
    "success",
    "exit-code",
    "timeout",
    "signal",
    "oom-kill",
    "core-dump",
    "resources",
)


def services(path: Path) -> list[JsonObject]:
    seen: dict[str, JsonObject] = {}
    with path.open("rb") as stream:
        for line in stream:
            if len(line) > 8192:
                raise ValueError("Oversized accounting observation")
            row: object = json.loads(line, object_pairs_hook=JsonObject)
            if not isinstance(row, JsonObject):
                raise ValueError("Expected accounting object")
            identity = row.get("InvocationID")
            if not isinstance(identity, str) or not _INVOCATION.fullmatch(identity):
                raise ValueError("Invalid service invocation")
            result = row.get("Result")
            item = JsonObject(
                invocation=identity,
                status=result if result in _RESULTS else "unknown",
                elapsed_us=_delta(
                    row.get("ExecMainStartTimestampMonotonic"),
                    row.get("ExecMainExitTimestampMonotonic"),
                ),
                tree_cpu_ns=_number(row.get("CPUUsageNSec")),
                cgroup_peak_bytes=_number(row.get("MemoryPeak")),
                swap_peak_bytes=_number(row.get("MemorySwapPeak")),
                pressure=_pressure(row),
            )
            if seen.setdefault(identity, item) != item:
                raise ValueError("Conflicting service invocation")
    return list(seen.values())
