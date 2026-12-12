"""Prune aged Agent Ops state files while keeping live runs and latest.md."""

from __future__ import annotations

import shutil
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from pathlib import Path

_LIVE_RUNS = frozenset({"running", "paused", "draining", "wrapping-up"})
_KEEP_GARDEN = frozenset({"latest.md"})


@dataclass(frozen=True)
class StateCleanup:
    """Counts of aged state files previewed or removed."""

    removed: int = 0
    kept: int = 0


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _old(path: Path, cutoff: float) -> bool:
    stamp = _mtime(path)
    return stamp is not None and stamp < cutoff


def _event_ts(line: str) -> float | None:
    raw = loads_object(line)
    if raw is None:
        return None
    stamp = raw.get("ts")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    return float(stamp)


def prune_events(path: Path, cutoff: float, *, apply: bool) -> StateCleanup:
    """Drop events.jsonl lines older than ``cutoff`` and keep undated lines."""
    if not path.is_file():
        return StateCleanup()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return StateCleanup()
    kept: list[str] = []
    removed = 0
    for line in lines:
        stamp = _event_ts(line)
        if stamp is not None and stamp < cutoff:
            removed += 1
            continue
        kept.append(line)
    if apply and removed:
        path.write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
    return StateCleanup(removed, len(kept))


def _run_live(folder: Path) -> bool:
    record = folder / "run.json"
    try:
        raw = loads_object(record.read_text(encoding="utf-8"))
    except OSError:
        return False
    status = raw.get("status") if raw is not None else None
    return isinstance(status, str) and status in _LIVE_RUNS


def _prune_files(folder: Path, cutoff: float, *, apply: bool) -> StateCleanup:
    if not folder.is_dir():
        return StateCleanup()
    removed = 0
    kept = 0
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.is_symlink():
            kept += 1
            continue
        if not _old(path, cutoff):
            kept += 1
            continue
        removed += 1
        if apply:
            path.unlink(missing_ok=True)
    return StateCleanup(removed, kept)


def _prune_runs(folder: Path, cutoff: float, *, apply: bool) -> StateCleanup:
    if not folder.is_dir():
        return StateCleanup()
    removed = 0
    kept = 0
    for path in sorted(folder.iterdir()):
        live = _run_live(path)
        aged = _old(path, cutoff)
        if not path.is_dir() or path.is_symlink() or live or not aged:
            kept += 1
            continue
        removed += 1
        if apply:
            shutil.rmtree(path)
    return StateCleanup(removed, kept)


def _prune_garden(folder: Path, cutoff: float, *, apply: bool) -> StateCleanup:
    if not folder.is_dir():
        return StateCleanup()
    removed = 0
    kept = 0
    files = [*folder.glob("*.md"), *folder.glob("divisions/*.md")]
    for path in sorted(files):
        if path.name in _KEEP_GARDEN or not _old(path, cutoff):
            kept += 1
            continue
        removed += 1
        if apply:
            path.unlink(missing_ok=True)
    return StateCleanup(removed, kept)


def prune_state(state_dir: Path, retention_days: float, *, apply: bool) -> StateCleanup:
    """Prune aged events, dispatches, ended runs, prompts, and garden logs."""
    cutoff = time.time() - max(0.0, retention_days) * 86400.0
    parts = (
        prune_events(state_dir / "events.jsonl", cutoff, apply=apply),
        _prune_files(state_dir / "dispatches", cutoff, apply=apply),
        _prune_runs(state_dir / "runs", cutoff, apply=apply),
        _prune_files(state_dir / "prompts", cutoff, apply=apply),
        _prune_garden(state_dir / "garden", cutoff, apply=apply),
    )
    return StateCleanup(
        sum(part.removed for part in parts),
        sum(part.kept for part in parts),
    )
