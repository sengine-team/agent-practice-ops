from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree, runs
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class StateCleanup:
    removed: int = 0


def _event_ts(line: str) -> float | None:
    raw = loads_object(line)
    stamp = None if raw is None else raw.get("ts")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    return float(stamp)


def prune_events(path: Path, cutoff: float, *, apply: bool) -> StateCleanup:
    with runs.file_lock(path) if apply else nullcontext():
        if not path.is_file():
            return StateCleanup()
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            return StateCleanup()
        kept = [
            line
            for line in lines
            if (stamp := _event_ts(line)) is None or stamp >= cutoff
        ]
        removed = len(lines) - len(kept)
        if apply and removed:
            runs.atomic_write(path, "".join(f"{line}\n" for line in kept))
        return StateCleanup(removed)


def waiting_dispatch_ids(state: Path) -> frozenset[str]:
    """Return dispatch IDs with an open ``blocker`` or ``decision`` brief."""
    return frozenset(
        b.run_id
        for b in dispatch_worktree.worker_reports(state)
        if b.severity in ("blocker", "decision") and b.resolved is None
    )
