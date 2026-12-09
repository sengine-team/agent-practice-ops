"""Prune stale ended/unbound session files from ``agent-ops`` state."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.divisions_io import file_lock
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from pathlib import Path

_LIVE_RUN_STATUSES = frozenset({"running", "paused", "draining", "wrapping-up"})


def _live_run_ids(state_dir: Path) -> set[str]:
    runs_dir = state_dir / "runs"
    if not runs_dir.is_dir():
        return set()
    live: set[str] = set()
    for path in runs_dir.glob("*/run.json"):
        try:
            raw = loads_object(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if raw is not None and raw.get("status") in _LIVE_RUN_STATUSES:
            run_id = raw.get("id")
            if isinstance(run_id, str) and run_id:
                live.add(run_id)
    return live


def _session_run_id(path: Path) -> str:
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    if raw is None:
        return ""
    val = raw.get("run_id")
    return val if isinstance(val, str) else ""


def prune_sessions(state_dir: Path, cutoff: float, *, dry_run: bool) -> list[Path]:
    """Delete session JSON files older than ``cutoff`` that belong to no live run."""
    sessions_dir = state_dir / "sessions"
    if not sessions_dir.is_dir():
        return []
    live_runs = _live_run_ids(state_dir)
    pruned: list[Path] = []
    for path in sorted(sessions_dir.glob("*.json")):
        with file_lock(path):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                continue
            run_id = _session_run_id(path)
            if run_id and run_id in live_runs:
                continue
            if not dry_run:
                path.unlink(missing_ok=True)
            pruned.append(path)
    return pruned
