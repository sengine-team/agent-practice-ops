"""Read ``[offload_policy]`` and persist the round-robin cursor."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, TypeGuard

from agent_ops.jsontypes import is_list, loads_object
from agent_ops.paths import state_dir
from agent_ops.runs import atomic_write, file_lock

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.offload_host import OffloadHost

STRATEGIES = ("least_loaded", "round_robin", "local_first")
DEFAULT_MACHINES = ("local", "auto")
OFFLOAD_ONLY = "offload"
AUTO_MACHINES = frozenset({"auto", OFFLOAD_ONLY})


def auto_candidates(
    machine: str, local: OffloadHost, hosts: Sequence[OffloadHost]
) -> tuple[OffloadHost, ...]:
    """``offload`` places like ``auto`` but never on this machine.

    This machine stays in the list at a zero CPU cap, so it is never picked but
    still counts as a host that could take the workload once it has room.
    """
    if machine == OFFLOAD_ONLY:
        return (replace(local, max_cpu_pct=0), *hosts)
    return (local, *hosts)


@dataclass(frozen=True)
class OffloadPolicy:
    """Scheduling strategy and default machine for dispatch."""

    strategy: str = "least_loaded"
    default_machine: str = "local"


def default_machine(path: Path) -> str:
    """Return ``auto`` only when policy asks and an enabled offload host exists."""
    try:
        policy = load_policy(path)
        enabled = _has_enabled_host(path)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return "local"
    if policy.default_machine != "auto":
        return "local"
    return "auto" if enabled else "local"


def load_policy(path: Path) -> OffloadPolicy:
    """Parse ``[offload_policy]``. A missing table keeps local defaults."""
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
    machine = raw.get("default_machine", "local")
    if not isinstance(machine, str) or machine not in DEFAULT_MACHINES:
        raise ValueError(f"unknown default_machine {machine!r}")
    return OffloadPolicy(strategy, machine)


def _is_object_map(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _has_enabled_host(path: Path) -> bool:
    if not path.is_file():
        return False
    parsed: dict[str, object] = tomllib.loads(path.read_text(encoding="utf-8"))
    raw = parsed.get("offload")
    if not is_list(raw):
        return False
    return any(_host_enabled(item) for item in raw if _is_object_map(item))


def _host_enabled(table: dict[str, object]) -> bool:
    value = table.get("enabled", True)
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    raise TypeError("offload boolean field has the wrong type")


def cursor_file() -> Path:
    """Return the persisted auto-selection cursor path."""
    return state_dir() / "offload_cursor.json"


def read_cursor() -> str:
    """Return the last chosen host name, or empty."""
    path = cursor_file()
    if not path.is_file():
        return ""
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return ""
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
