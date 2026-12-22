"""Run locally staged readers on already-open inputs. Python owns every write."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from typing import BinaryIO

_MIN_BYTES = 256 * 1024


def _helper(name: str) -> Path:
    return Path.home() / ".local/libexec/agent-ops" / name


def event_count(source: BinaryIO, cutoff: float) -> int | None:
    """Return None with the file rewound when the native scan cannot finish."""
    if os.fstat(source.fileno()).st_size < _MIN_BYTES:
        return None
    helper = _helper("ops-event-count-v1")
    if not helper.is_file():
        return None
    try:
        raw = subprocess.run(
            [str(helper), str(cutoff)],
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        ).stdout
        if raw.endswith(b"\n") and raw[:-1].isdigit() and len(raw) <= 21:
            return int(raw)
    except (OSError, subprocess.SubprocessError):
        pass
    _ = source.seek(0)
    return None


def _natural(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("invalid metric")
    return value


def _report_shape(
    data: JsonObject, operations: dict[str, set[str]], sources: set[str]
) -> bool:
    groups = data.get("groups")
    ranked = data.get("ranked_by_cpu")
    overlap = data.get("peak_overlap")
    if (
        data.get("window") != "entry-to-exit"
        or data.get("cpu") != "self"
        or not isinstance(groups, JsonObject)
        or not isinstance(overlap, JsonObject)
        or overlap.keys() != operations.keys()
        or not is_list(ranked)
    ):
        return False
    _ = _natural(data.get("rejected"))
    for value in overlap.values():
        _ = _natural(value)
    return _ranked_groups(groups, ranked, operations, sources)


def _ranked_groups(
    groups: JsonObject,
    ranked: list[object],
    operations: dict[str, set[str]],
    sources: set[str],
) -> bool:
    cpu: dict[str, int] = {}
    for key, row in groups.items():
        kind, op, source = key.split("/")
        if (
            op not in operations.get(kind, set())
            or source not in sources
            or not isinstance(row, JsonObject)
        ):
            return False
        count = _natural(row.get("count"))
        if not count or _natural(row.get("errors")) > count:
            return False
        if _natural(row.get("p50_ns")) > _natural(row.get("p95_ns")):
            return False
        if row.get("peak_rss_kib", -1) is not None:
            _ = _natural(row.get("peak_rss_kib"))
        cpu[key] = _natural(row.get("cpu_us"))
    return ranked == sorted(cpu, key=lambda key: (-cpu[key], key))


def telemetry(
    fds: tuple[int, ...], operations: dict[str, set[str]], sources: set[str]
) -> JsonObject | None:
    """Read independent segment offsets while the caller holds the telemetry lock."""
    if sum(os.fstat(fd).st_size for fd in fds) < _MIN_BYTES:
        return None
    helper = _helper("ops-telemetry-v1")
    if not helper.is_file():
        return None
    config = {
        "operations": {k: sorted(v) for k, v in operations.items()},
        "sources": sorted(sources),
    }
    try:
        raw = subprocess.run(
            [str(helper), *(f"/proc/self/fd/{fd}" for fd in fds)],
            pass_fds=fds,
            input=json.dumps(config).encode() + b"\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        ).stdout
        data = loads_object(raw.decode())
        if data is not None and _report_shape(data, operations, sources):
            return data
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        pass
    for fd in fds:
        _ = os.lseek(fd, 0, os.SEEK_SET)
    return None
