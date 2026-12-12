"""Read ``[offload_policy]`` and persist the round-robin cursor."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import loads_object
from agent_ops.paths import state_dir
from agent_ops.runs import atomic_write, file_lock

if TYPE_CHECKING:
    from pathlib import Path

STRATEGIES = ("least_loaded", "round_robin", "local_first")


@dataclass(frozen=True)
class OffloadPolicy:
    """Scheduling strategy for ``--machine auto``."""

    strategy: str = "least_loaded"


def load_policy(path: Path) -> OffloadPolicy:
    """Parse ``[offload_policy]``. A missing table keeps ``least_loaded``."""
    if not path.is_file():
        return OffloadPolicy()
    parsed: dict[str, object] = tomllib.loads(path.read_text(encoding="utf-8"))
    raw = parsed.get("offload_policy")
    if raw is None:
        return OffloadPolicy()
    if not _is_object_map(raw):
        raise TypeError("offload_policy must be a table")
    strategy = raw.get("strategy", "least_loaded")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise ValueError(f"unknown offload strategy {strategy!r}")
    return OffloadPolicy(strategy)


def _is_object_map(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def cursor_file() -> Path:
    """Return the persisted auto-selection cursor path."""
    return state_dir() / "offload_cursor.json"


def read_cursor() -> str:
    """Return the last chosen host name, or empty."""
    path = cursor_file()
    if not path.is_file():
        return ""
    raw = loads_object(path.read_text(encoding="utf-8"))
    last = raw.get("last") if raw is not None else None
    return last if isinstance(last, str) else ""


def write_cursor(name: str) -> None:
    """Persist the last chosen host name."""
    path = cursor_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path):
        atomic_write(path, json.dumps({"last": name}) + "\n")


def next_name(names: tuple[str, ...], last: str) -> str:
    """Return the next name after ``last`` in sorted order."""
    ordered = tuple(sorted(names))
    if not ordered:
        raise ValueError("no eligible offload host")
    if last not in ordered:
        return ordered[0]
    return ordered[(ordered.index(last) + 1) % len(ordered)]
