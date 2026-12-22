"""Build watches."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

from agent_ops import build_probes, host_os
from agent_ops.build_probes import Budget
from agent_ops.build_sampling import LIMIT as _LIMIT
from agent_ops.build_sampling import save as _save

type Lookup = Callable[[str, str, float], str]


def boot_id(budget: Budget) -> str:
    if host_os.lacks_proc(build_probes.PROC):
        budget.charge_read()
        return host_os.boot_id()
    return budget.read(build_probes.PROC / "sys/kernel/random/boot_id").strip()


def read_watch(path: Path) -> JsonObject:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb"
    ) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("invalid heartbeat")
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("oversize heartbeat")
    data: object = json.loads(raw.decode(), object_pairs_hook=JsonObject)
    if not isinstance(data, JsonObject):
        raise ValueError("invalid heartbeat")
    return data


class Arguments(argparse.Namespace):
    build_action: str
    build_dispatch: str
    build_worktree: Path
    probe: list[str]
    quiet_seconds: int
    build_argv: list[str]


def watch_view(slot: JsonObject, lifecycle: str, same_boot: bool) -> JsonObject:
    sample = slot.get("sample")
    status = slot["status"] if same_boot and lifecycle == "active" else "unknown"
    age = None
    if isinstance(sample, JsonObject):
        age = time.monotonic_ns() - int(str(sample["mono"]))
        uptime = host_os.boottime_ns() - int(str(sample["uptime"]))
        wall = time.time_ns() - int(str(sample["wall"]))
        if (
            not 0 <= age <= 90_000_000_000
            or not 0 <= uptime <= 90_000_000_000
            or max(abs(age - uptime), abs(wall - uptime)) > 1_000_000_000
        ):
            status = "unknown"
    elif status != "exited":
        status = "unknown"
    return JsonObject(
        dispatch=slot["dispatch"],
        worktree=slot["worktree"],
        lifecycle=lifecycle,
        status=status,
        notice=slot.get("notice"),
        age_ns=age,
        evidence=sample,
        last_progress_ns=slot.get("last_progress_ns"),
    )


LEGACY = "build-heartbeat.json"

INVALID = (OSError, KeyError, TypeError, ValueError, IndexError, RecursionError)


def keyed(state: Path, dispatch: str) -> Path:
    digest = hashlib.sha256(dispatch.encode()).hexdigest()
    return state / f"build-heartbeat-{digest}.json"


def target(state: Path, dispatch: str) -> Path:
    if not dispatch:
        raise ValueError("dispatch ID required")
    legacy = state / LEGACY
    with suppress(*INVALID):
        if read_watch(legacy).get("dispatch") == dispatch:
            return legacy
    return keyed(state, dispatch)


def watches(state: Path) -> Generator[Path]:
    legacy = state / LEGACY
    if os.path.lexists(legacy):
        yield legacy
    yield from state.glob("build-heartbeat-*.json")


def load_watch(path: Path) -> JsonObject:
    slot = read_watch(path)
    if path.name != LEGACY and path != keyed(path.parent, str(slot["dispatch"])):
        raise ValueError("heartbeat identity mismatch")
    return slot


def stalls(state: Path, lookup: Lookup) -> list[tuple[Path, str]]:
    """Return fresh alerts without letting a damaged watch hide another."""
    deadline = time.monotonic() + 1
    return [
        alert for path in watches(state) if (alert := _stall(path, lookup, deadline))
    ]


def _stall(path: Path, lookup: Lookup, deadline: float) -> tuple[Path, str] | None:
    """Render a current advisory only while the matching dispatch is active."""
    try:
        slot = load_watch(path)
        if slot["status"] != "stalled":
            return None
        dispatch, worktree = str(slot["dispatch"]), str(slot["worktree"])
        budget = Budget(deadline)
        lifecycle = lookup(dispatch, worktree, budget.deadline)
        boot = boot_id(budget)
        view = watch_view(slot, lifecycle, bool(boot) and slot.get("boot") == boot)
        sample = view["evidence"]
        if (
            view["status"] != "stalled"
            or not isinstance(sample, JsonObject)
            or sample["cpu_covered"] is not True
            or sample["files_covered"] is not True
        ):
            return None
        quiet = (int(str(sample["mono"])) - int(str(sample["since"]))) // 1_000_000_000
        if quiet < max(1800, int(str(slot["quiet_seconds"]))):
            return None
        age = int(str(view["age_ns"])) // 1_000_000_000
        return (
            Path(worktree),
            f"stall:{dispatch} no CPU or file progress for {quiet}s, sampled {age}s ago. Inspect the build before retrying.",
        )
    except INVALID:
        return None


def provision_watch(
    args: Arguments, path: Path, lookup: Lookup, budget: Budget
) -> list[str]:
    if any(os.environ.get(key) for key in ("AGENT_OPS_DISPATCH_ID", "AGENT_RUNS_UNIT")):
        raise ValueError("operator provisioning only")
    if any(
        os.environ.get(key, "") not in ("", "route", "oversee")
        for key in ("AGENT_RUNS_MODE", "AGENT_OPS_MODE")
    ):
        raise ValueError("operator provisioning only")
    worktree = str(args.build_worktree.resolve(strict=True))
    if (
        os.path.lexists(path)
        or not args.build_dispatch
        or lookup(args.build_dispatch, worktree, budget.deadline) != "active"
    ):
        raise ValueError("requires unregistered dispatch and active worktree")
    _save(
        path,
        JsonObject(
            dispatch=args.build_dispatch, worktree=worktree, status="unregistered"
        ),
        budget,
    )
    return []
