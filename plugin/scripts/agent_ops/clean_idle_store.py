"""State loading and idle-tracker persistence for ``agent-ops clean``."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_receipt,
    clean_sessions,
    dispatch_worktree,
    divisions,
    interactive_store,
)
from agent_ops.clean_run_unit_state import field as field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping

_IDLE_TRACKER_FILE = "clean-idle.json"


@dataclass(frozen=True)
class IdleEntry:
    """First-seen idle timestamp and Herdr state sequence for one worker pane."""

    pane_id: str
    since: float
    seq: int | None = None
    quiet_since: float = float("-inf")


@dataclass(frozen=True)
class IdleContext:
    """Snapshot of ended runs, dispatch worktrees, and filed briefs for one sweep."""

    state_dir: Path
    ended_runs: frozenset[str]
    by_agent: Mapping[str, dispatch_worktree.DispatchWorktree]
    by_worktree: Mapping[str, dispatch_worktree.DispatchWorktree]
    by_dispatch: Mapping[str, dispatch_worktree.DispatchWorktree]
    brief_runs: frozenset[str]
    live_runs: frozenset[str]
    dispatch_by_pane: Mapping[str, str] = dc_field(default_factory=dict[str, str])
    dispatch_by_agent: Mapping[str, str] = dc_field(default_factory=dict[str, str])
    remote: bool = False
    waiting: Mapping[str, str] = dc_field(default_factory=dict[str, str])


def pane_key(machine: str, pane_id: str) -> str:
    """Namespace remote pane IDs for the idle tracker and sweep results."""
    return f"{machine}/{pane_id}" if machine else pane_id


def _int_field(row: JsonObject | None, key: str) -> int | None:
    val = row.get(key) if row is not None else None
    return None if isinstance(val, bool) or not isinstance(val, int) else val


def _float_field(row: JsonObject | None, key: str) -> float | None:
    v = row.get(key) if row is not None else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def session_run_ended(
    ctx: IdleContext, pane: JsonObject, agent: JsonObject | None
) -> bool:
    """Whether either Herdr row identifies a session bound to an ended run."""
    for row in (pane, agent):
        sess = row.get("agent_session") if row is not None else None
        sid = field(sess, "value") if isinstance(sess, JsonObject) else ""
        if sid and Path(sid).name == sid:
            path = ctx.state_dir / "sessions" / f"{sid}.json"
            if field(clean_sessions.read_obj(path), "run_id") in ctx.ended_runs:
                return True
    return False


def _run_state(state_dir: Path) -> tuple[frozenset[str], frozenset[str]]:
    ended: set[str] = set()
    live: set[str] = set()
    for path in (state_dir / "runs").glob("*/run.json"):
        if (row := clean_sessions.read_obj(path)) is None:
            continue
        rid = field(row, "id") or path.parent.name
        (live if row.get("status") in clean_sessions.LIVE_RUN_STATUSES else ended).add(
            rid
        )
    return frozenset(ended), frozenset(live)


def load_idle_context(state_dir: Path, machine: str = "") -> IdleContext:
    """Load ended runs, dispatch worktrees, and brief run IDs from ``state_dir``."""
    worktrees = () if machine else dispatch_worktree.load_worktrees(state_dir)
    ended, live = _run_state(state_dir)
    allowed = frozenset({machine}) if machine else frozenset({"", "local"})
    by_pane, by_agent = clean_receipt.load_dispatch_launches(state_dir, allowed)
    bound = frozenset(by_pane.values())
    by_agent = {agent: did for agent, did in by_agent.items() if did in bound}
    return IdleContext(
        state_dir,
        ended,
        {r.agent: r for r in worktrees if r.agent},
        {r.worktree.rstrip("/"): r for r in worktrees if r.worktree},
        {r.dispatch_id: r for r in worktrees if r.dispatch_id},
        clean_receipt.completion_brief_run_ids(state_dir),
        live,
        by_pane,
        by_agent,
        remote=bool(machine),
        waiting=clean_receipt.waiting_briefs(state_dir),
    )


def load_idle_tracker(state_dir: Path) -> dict[str, IdleEntry]:
    """Read tracked idle worker panes from ``<state_dir>/clean-idle.json``."""
    rows = divisions.read_json_list(state_dir / _IDLE_TRACKER_FILE)
    return {
        pid: IdleEntry(
            pid, since, _int_field(r, "seq"), _float_field(r, "quiet") or since
        )
        for r in rows
        if (pid := interactive_store.str_field(r, "pane_id"))
        and (since := _float_field(r, "since")) is not None
    }


def save_idle_tracker(state_dir: Path, entries: Mapping[str, IdleEntry]) -> None:
    """Atomically persist tracked idle worker panes under a file lock."""
    target = state_dir / _IDLE_TRACKER_FILE
    rows = [
        {"pane_id": e.pane_id, "since": e.since, "seq": e.seq, "quiet": e.quiet_since}
        for _, e in sorted(entries.items())
    ]
    with divisions.file_lock(target):
        divisions.write_json_list(target, rows)


def idle_entry_for_pane(
    pid: str,
    pane: JsonObject,
    ag: JsonObject | None,
    tracked: Mapping[str, IdleEntry],
    moment: float,
) -> IdleEntry:
    """Keep the first idle start while tracked; restart the quiet clock on a new seq."""
    seq = _int_field(ag, "state_change_seq")
    seq = _int_field(pane, "state_change_seq") if seq is None else seq
    prev = tracked.get(pid, IdleEntry(pid, moment, None, moment))
    since = prev.since
    exp = _float_field(pane, "idle_since")
    exp = _float_field(ag, "idle_since") if exp is None else exp
    start = min(since, exp) if exp is not None else since
    quiet = prev.quiet_since if prev.seq == seq else moment
    return IdleEntry(pid, start, seq, max(quiet, start))


def persist_idle_state(
    state_dir: Path,
    next_tracked: dict[str, IdleEntry],
    live: set[str],
    skipped: list[str],
) -> None:
    """Keep skipped-host entries and persist idle tracker when changed."""
    tracked = load_idle_tracker(state_dir)
    for key, entry in tracked.items():
        if any(key.startswith(pfx) for pfx in skipped):
            next_tracked.setdefault(key, entry)
            live.add(key)
    if next_tracked != tracked:
        save_idle_tracker(state_dir, next_tracked)
