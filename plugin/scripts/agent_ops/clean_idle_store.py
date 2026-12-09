"""State loading and idle-tracker persistence for ``agent-ops clean``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import clean_sessions, dispatch_worktree, divisions, interactive_store
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

_IDLE_TRACKER_FILE = "clean-idle.json"


@dataclass(frozen=True)
class IdleEntry:
    """First-seen idle timestamp and Herdr state sequence for one worker pane."""

    pane_id: str
    since: float
    seq: int | None = None


@dataclass(frozen=True)
class IdleContext:
    """Snapshot of ended runs, dispatch worktrees, and filed briefs for one sweep."""

    state_dir: Path
    ended_runs: frozenset[str]
    by_agent: Mapping[str, dispatch_worktree.DispatchWorktree]
    by_worktree: Mapping[str, dispatch_worktree.DispatchWorktree]
    by_dispatch: Mapping[str, dispatch_worktree.DispatchWorktree]
    brief_runs: frozenset[str]


def field(row: JsonObject | None, key: str) -> str:
    """Return a string field from ``row``, or empty string when missing."""
    return interactive_store.str_field(row, key) if row is not None else ""


def _int_field(row: JsonObject | None, key: str) -> int | None:
    if row is None:
        return None
    val = row.get(key)
    return None if isinstance(val, bool) or not isinstance(val, int) else val


def _float_field(row: JsonObject | None, key: str) -> float | None:
    if row is None:
        return None
    val = row.get(key)
    return (
        None
        if isinstance(val, bool) or not isinstance(val, (int, float))
        else float(val)
    )


def _ended_run_id(path: Path) -> str:
    try:
        raw = loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    if raw is None or raw.get("status") in clean_sessions.LIVE_RUN_STATUSES:
        return ""
    return interactive_store.str_field(raw, "id") or path.parent.name


def _ended_run_ids(state_dir: Path) -> frozenset[str]:
    runs_dir = state_dir / "runs"
    if not runs_dir.is_dir():
        return frozenset()
    return frozenset(
        rid for path in runs_dir.glob("*/run.json") if (rid := _ended_run_id(path))
    )


def _brief_run_ids(state_dir: Path) -> frozenset[str]:
    briefs_dir = state_dir / "briefs"
    if not briefs_dir.is_dir():
        return frozenset()
    return frozenset(
        rid
        for path in briefs_dir.glob("*.json")
        for raw in divisions.read_json_list(path)
        if (rid := interactive_store.str_field(raw, "run_id"))
    )


def load_idle_context(state_dir: Path) -> IdleContext:
    """Load ended runs, dispatch worktrees, and brief run IDs from ``state_dir``."""
    worktrees = dispatch_worktree.load_worktrees(state_dir)
    return IdleContext(
        state_dir=state_dir,
        ended_runs=_ended_run_ids(state_dir),
        by_agent={rec.agent: rec for rec in worktrees if rec.agent},
        by_worktree={
            rec.worktree.rstrip("/"): rec for rec in worktrees if rec.worktree
        },
        by_dispatch={rec.dispatch_id: rec for rec in worktrees if rec.dispatch_id},
        brief_runs=_brief_run_ids(state_dir),
    )


def load_idle_tracker(state_dir: Path) -> dict[str, IdleEntry]:
    """Read tracked idle worker panes from ``<state_dir>/clean-idle.json``."""
    found: dict[str, IdleEntry] = {}
    for row in divisions.read_json_list(state_dir / _IDLE_TRACKER_FILE):
        pane_id = interactive_store.str_field(row, "pane_id")
        since = _float_field(row, "since")
        if pane_id and since is not None:
            found[pane_id] = IdleEntry(pane_id, since, _int_field(row, "seq"))
    return found


def save_idle_tracker(state_dir: Path, entries: Mapping[str, IdleEntry]) -> None:
    """Atomically persist tracked idle worker panes under a file lock."""
    target = state_dir / _IDLE_TRACKER_FILE
    payload = [
        {"pane_id": entry.pane_id, "since": entry.since, "seq": entry.seq}
        for _, entry in sorted(entries.items())
    ]
    with divisions.file_lock(target):
        divisions.write_json_list(target, payload)


def idle_entry_for_pane(
    pane_id: str,
    pane: JsonObject,
    agent: JsonObject | None,
    tracked: Mapping[str, IdleEntry],
    moment: float,
) -> IdleEntry:
    """Resolve the effective idle start timestamp and sequence for an idle pane."""
    seq = _int_field(agent, "state_change_seq")
    if seq is None:
        seq = _int_field(pane, "state_change_seq")
    prev = tracked.get(pane_id)
    since = prev.since if prev is not None and prev.seq == seq else moment
    explicit = _float_field(pane, "idle_since")
    if explicit is None:
        explicit = _float_field(agent, "idle_since")
    if explicit is not None:
        since = min(since, explicit)
    return IdleEntry(pane_id, since, seq)
