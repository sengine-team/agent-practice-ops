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
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

_IDLE_TRACKER_FILE = "clean-idle.json"


@dataclass(frozen=True)
class IdleEntry:
    """First-seen idle timestamp and Herdr state sequence for one worker pane."""

    pane_id: str
    since: float
    seq: int | None = None


def _empty_map() -> dict[str, str]:
    return {}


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
    dispatch_by_pane: Mapping[str, str] = dc_field(default_factory=_empty_map)
    dispatch_by_agent: Mapping[str, str] = dc_field(default_factory=_empty_map)
    remote: bool = False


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


def _read_object(path: Path) -> JsonObject | None:
    try:
        return loads_object(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def session_run_ended(
    ctx: IdleContext, pane: JsonObject, agent: JsonObject | None
) -> bool:
    """Whether either Herdr row identifies a session bound to an ended run."""
    for row in (pane, agent):
        sess = row.get("agent_session") if row is not None else None
        sid = field(sess, "value") if isinstance(sess, JsonObject) else ""
        if sid and Path(sid).name == sid:
            path = ctx.state_dir / "sessions" / f"{sid}.json"
            if field(_read_object(path), "run_id") in ctx.ended_runs:
                return True
    return False


def _run_state(state_dir: Path) -> tuple[frozenset[str], frozenset[str]]:
    ended: set[str] = set()
    live: set[str] = set()
    for path in (state_dir / "runs").glob("*/run.json"):
        row = _read_object(path)
        if row is None:
            continue
        rid = field(row, "id") or path.parent.name
        runs = live if row.get("status") in clean_sessions.LIVE_RUN_STATUSES else ended
        runs.add(rid)
    return frozenset(ended), frozenset(live)


def load_idle_context(state_dir: Path, machines: Collection[str] = ()) -> IdleContext:
    """Load ended runs, dispatch worktrees, and brief run IDs from ``state_dir``."""
    remote = bool(machines)
    worktrees = () if remote else dispatch_worktree.load_worktrees(state_dir)
    ended, live = _run_state(state_dir)
    by_pane, by_agent = clean_receipt.load_dispatch_launches(state_dir, machines)
    return IdleContext(
        state_dir=state_dir,
        ended_runs=ended,
        by_agent={rec.agent: rec for rec in worktrees if rec.agent},
        by_worktree={
            rec.worktree.rstrip("/"): rec for rec in worktrees if rec.worktree
        },
        by_dispatch={rec.dispatch_id: rec for rec in worktrees if rec.dispatch_id},
        brief_runs=clean_receipt.completion_brief_run_ids(state_dir),
        live_runs=live,
        dispatch_by_pane=by_pane,
        dispatch_by_agent=by_agent,
        remote=remote,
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


def keep_unreachable(
    prev_idle: Mapping[str, IdleEntry],
    prev_nudged: Mapping[str, str],
    next_tracked: dict[str, IdleEntry],
    prefix: str,
) -> set[str]:
    """Preserve prior tracker entries for one unreachable local or remote Herdr."""
    all_keys = (*prev_idle, *prev_nudged)
    keys = {k for k in all_keys if (k.startswith(prefix) if prefix else "/" not in k)}
    for k in keys & prev_idle.keys():
        next_tracked[k] = prev_idle[k]
    return keys
