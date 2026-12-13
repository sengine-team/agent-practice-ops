"""Judge one worker pane per call: close it, hold it, or track it as idle."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    clean_hold,
    clean_idle,
    clean_idle_store,
    divisions,
    interactive_store,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

_CLOSEABLE_STATUSES = frozenset({"exited", "stopped"})
DEFAULT_IDLE_GRACE = "10m"
DEFAULT_NUDGE_GRACE = clean_hold.DEFAULT_NUDGE_GRACE
_field = clean_idle_store.field


@dataclass(frozen=True)
class CleanOptions:
    """Options controlling one deterministic ``agent-ops clean`` sweep."""

    session_age: str = "7d"
    include_done: bool = True
    include_idle: bool = False
    idle_grace: str = DEFAULT_IDLE_GRACE
    nudge_grace: str = DEFAULT_NUDGE_GRACE
    dry_run: bool = False
    force: bool = False
    apply: bool = False
    host_sessions: bool = False


@dataclass(frozen=True)
class PaneEnv:
    """Herdr rows, dispatch state and cutoffs shared by every pane in a sweep."""

    worker_ws: Mapping[str, str]
    oversee_ws: Mapping[str, str]
    tab_labels: Mapping[str, str]
    agents_by_pane: Mapping[str, JsonObject]
    interactive_panes: frozenset[str]
    idle_ctx: clean_idle.IdleContext
    tracked_idle: Mapping[str, clean_idle.IdleEntry]
    moment: float
    idle_cutoff: float
    hold: clean_hold.HoldContext


type PendingClose = tuple[
    JsonObject, JsonObject | None, str, clean_idle.IdleEntry | None
]


@dataclass
class SweepAcc:
    """Panes closed, errors, idle entries and hold results gathered by a sweep."""

    closed: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    next_tracked: dict[str, clean_idle.IdleEntry] = field(default_factory=dict)
    hold: clean_hold.HoldTally = field(default_factory=clean_hold.HoldTally)
    pending: list[PendingClose] = field(default_factory=list)
    dirty_lines: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Sweep:
    """One sweep's shared state, options, Herdr runner and accumulator."""

    env: PaneEnv
    opts: CleanOptions
    herdr: Runner
    acc: SweepAcc


def _is_protected_pane(row: JsonObject, pane_id: str, env: PaneEnv) -> bool:
    lbls = (
        env.tab_labels.get(_field(row, "tab_id"), ""),
        _field(row, "tab_label"),
        _field(row, "label"),
    )
    who = (
        _field(env.agents_by_pane.get(pane_id), "name"),
        _field(row, "name"),
        _field(row, "agent_name"),
    )
    pfx = interactive_store.INTERACTIVE_PREFIX
    workspace = env.worker_ws.get(_field(row, "workspace_id"))
    unmanaged = workspace == divisions.GENERAL_WORKER_LABEL and not (
        any(lbl.startswith(divisions.GENERAL_WORKER_TAB_PREFIX) for lbl in lbls)
        or any(n.startswith("ao-") for n in who)
    )
    return (
        row.get("focused") is True
        or unmanaged
        or pane_id in env.interactive_panes
        or any(lbl.startswith(pfx) for lbl in lbls)
        or any(n == "oversee" or n.startswith("ovr-") for n in who)
    )


def _immediate_statuses(opts: CleanOptions) -> frozenset[str]:
    allowed = set(_CLOSEABLE_STATUSES)
    if opts.include_done:
        allowed.add("done")
    if opts.include_idle:
        allowed.add("idle")
    return frozenset(allowed)


def attempt_close(sweep: Sweep, pane_id: str, reason: str) -> bool:
    """Close a pane and record the result and reason in the sweep."""
    acc = sweep.acc
    if sweep.opts.dry_run:
        acc.closed[pane_id] = reason
        return True
    res = sweep.herdr(["pane", "close", pane_id])
    if res.returncode == 0:
        acc.closed[pane_id] = reason
        return True
    acc.errors.append(f"{pane_id}: {res.stderr.strip() or res.returncode}")
    return False


def _held(sweep: Sweep, row: JsonObject, agent: JsonObject | None, status: str) -> bool:
    if sweep.opts.force or status in _CLOSEABLE_STATUSES:
        return False
    pid, env = _field(row, "pane_id"), sweep.env
    if clean_idle.in_live_run_worktree(env.idle_ctx, row, agent):
        sweep.acc.hold.hold_pane(pid, "live run worktree")
        return True
    record = clean_idle.dispatch_record_for_pane(env.idle_ctx, row, agent)
    if clean_idle.has_deleted_worktree(row, agent, record):
        return False
    did = clean_idle.dispatch_id_for_pane(env.idle_ctx, row, agent)
    if agent is None and record is None and not did:
        return False
    entry = clean_idle.idle_entry_for_pane(
        pid, row, agent, env.tracked_idle, env.moment
    )
    verdict = clean_hold.judge(env.hold, record, pid, entry.since, did)
    if sweep.acc.hold.add(pid, verdict):
        sweep.acc.next_tracked[pid] = entry
    return verdict.held


def _close_reason(opts: CleanOptions, status: str) -> str:
    prefix = "forced: " if opts.force else ""
    return f"{prefix}agent status {status}"


def close_pending(sweep: Sweep, blocked: frozenset[str] = frozenset()) -> None:
    """Close queued worker panes unless dirty-pane reporting failed for them."""
    for row, _agent, reason, entry in sweep.acc.pending:
        pid = _field(row, "pane_id")
        closed = pid not in blocked and attempt_close(sweep, pid, reason)
        if not closed and entry is not None:
            sweep.acc.next_tracked[pid] = entry


def evaluate_pane(row: JsonObject, sweep: Sweep) -> None:
    """Queue a pane to close, hold it, or keep tracking it as idle."""
    env, opts, acc = sweep.env, sweep.opts, sweep.acc
    pid = _field(row, "pane_id")
    if not pid or _field(row, "workspace_id") not in env.worker_ws:
        return
    if _is_protected_pane(row, pid, env):
        return
    agent = env.agents_by_pane.get(pid)
    raw = _field(row, "agent_status") or _field(agent, "agent_status")
    status = raw.strip().lower()
    if status in _immediate_statuses(opts):
        if not _held(sweep, row, agent, status):
            acc.pending.append((row, agent, _close_reason(opts, status), None))
        return
    bare = status in ("", "unknown") and agent is None
    if (status != "idle" and not bare) or not opts.include_done:
        return
    entry = clean_idle.idle_entry_for_pane(
        pid, row, agent, env.tracked_idle, env.moment
    )
    reason = clean_idle.idle_close_reason(
        env.idle_ctx, row, agent, entry, env.idle_cutoff
    )
    if reason and _held(sweep, row, agent, status):
        return
    if reason:
        acc.pending.append((row, agent, reason, entry))
    else:
        acc.next_tracked[pid] = entry
