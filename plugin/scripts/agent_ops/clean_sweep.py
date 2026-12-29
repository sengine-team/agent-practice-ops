"""Judge one worker pane per call: close it, hold it, or track it as idle."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    clean_hold,
    clean_idle,
    clean_idle_store,
    clean_remote,
    clean_run_units,
    clean_wait,
)
from agent_ops.clean_run_unit_state import FINISHED_STATUSES
from agent_ops.clean_run_units import live_run_hold_reason

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.clean_run_unit_state import WorktreePanes
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

_CLOSEABLE_STATUSES = frozenset({"exited", "stopped"})
DEFAULT_IDLE_GRACE, DEFAULT_NUDGE_GRACE = "10m", clean_hold.DEFAULT_NUDGE_GRACE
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
    shutdown_all: bool = False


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
    run_panes: Mapping[str, WorktreePanes]
    machine: str = ""
    remote_ssh: tuple[str, str] = ("", "")
    ssh_timed_out: set[str] = field(default_factory=set)
    stale_errors: Mapping[str, int] = field(default_factory=dict[str, int])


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
    pane_only: dict[str, str] = field(default_factory=dict[str, str])

    def merge(self, other: SweepAcc) -> None:
        self.closed.update(other.closed)
        self.pane_only.update(other.pane_only)
        self.errors.extend(other.errors)
        self.next_tracked.update(other.next_tracked)
        self.dirty_lines.extend(other.dirty_lines)
        dh, sh = self.hold, other.hold
        dh.held.extend(sh.held)
        dh.reasons.update(sh.reasons)
        dh.prompted.extend(sh.prompted)
        dh.prompted_for.update(sh.prompted_for)
        dh.errors.extend(sh.errors)
        dh.expired.update(sh.expired)


@dataclass(frozen=True)
class Sweep:
    """One sweep's shared state, options, Herdr runner and accumulator."""

    env: PaneEnv
    opts: CleanOptions
    herdr: Runner
    acc: SweepAcc


def _immediate_statuses(opts: CleanOptions) -> frozenset[str]:
    done = {"done"} if opts.include_done else set[str]()
    return _CLOSEABLE_STATUSES | done | ({"idle"} if opts.include_idle else set[str]())


def _receipt_held(
    sweep: Sweep,
    row: JsonObject,
    agent: JsonObject | None,
    binding: tuple[DispatchWorktree | None, str],
    status: str,
) -> bool:
    """Apply completion-receipt and dirty-worktree holds."""
    pid, env = _field(row, "pane_id"), sweep.env
    key, (record, did) = clean_idle_store.pane_key(env.machine, pid), binding
    if not (record or env.idle_ctx.remote) and clean_idle.has_deleted_worktree(
        row, agent, None
    ):
        return False
    if agent is None and record is None and not did:
        return False
    if env.machine and clean_remote.remote_dirty(
        *env.remote_ssh,
        clean_idle.pane_cwds(row, agent),
        timed_out=env.ssh_timed_out,
    ):
        sweep.acc.hold.hold_pane(key, "uncommitted worktree changes")
        return True
    if status in FINISHED_STATUSES:
        action = clean_run_units.finished_pane_action(env.hold, record, did, status)
        if action == "dirty":
            sweep.acc.hold.hold_pane(key, "uncommitted worktree changes")
            return True
        if action != "receipt":
            return False
    entry = clean_idle.idle_entry_for_pane(
        key, row, agent, env.tracked_idle, env.moment
    )
    verdict = clean_hold.judge(env.hold, record, pid, entry, did)
    if sweep.acc.hold.add(key, verdict):
        sweep.acc.next_tracked[key] = entry
    return verdict.held


def _held(sweep: Sweep, row: JsonObject, agent: JsonObject | None, status: str) -> bool:
    """Whether a candidate worker pane still needs to stay open."""
    if sweep.opts.force:
        return False
    pid, env, ctx = _field(row, "pane_id"), sweep.env, sweep.env.idle_ctx
    key = clean_idle_store.pane_key(env.machine, pid)
    if clean_hold.has_live_work(sweep.herdr, pid):
        sweep.acc.hold.hold_pane(key, "live background task or child process")
        return True
    if reason := live_run_hold_reason(ctx, env.hold.git, row, agent, env.run_panes):
        sweep.acc.hold.hold_pane(key, reason)
        return True
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    rec = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    if not clean_hold.is_auto_reapable(env.hold, rec, did):
        if _receipt_held(sweep, row, agent, (rec, did), status):
            return True
        if status not in FINISHED_STATUSES and clean_wait.active_dispatch_held(
            env.hold, rec, remote=ctx.remote
        ):
            sweep.acc.hold.hold_pane(key, "active dispatch")
            return True
    return False


def _evaluate_idle(
    row: JsonObject, ag: JsonObject | None, status: str, pid: str, sweep: Sweep
) -> None:
    env, key = sweep.env, clean_idle_store.pane_key(sweep.env.machine, pid)
    entry = clean_idle.idle_entry_for_pane(key, row, ag, env.tracked_idle, env.moment)
    reason = clean_idle.idle_close_reason(env.idle_ctx, row, ag, entry, env.idle_cutoff)
    if reason and not _held(sweep, row, ag, status):
        sweep.acc.pending.append((row, ag, reason, entry))
    elif not reason:
        sweep.acc.next_tracked[key] = entry


def evaluate_pane(row: JsonObject, sweep: Sweep) -> None:
    from agent_ops import clean_dirty

    env, opts, acc = sweep.env, sweep.opts, sweep.acc
    pid, ws_id = _field(row, "pane_id"), _field(row, "workspace_id")
    extra = set(env.oversee_ws) if opts.shutdown_all else set[str]()
    ws = set(env.worker_ws) | extra
    if not pid or ws_id not in ws:
        return
    if clean_dirty.is_protected_pane(row, pid, env, shutdown_all=opts.shutdown_all):
        return
    ag = env.agents_by_pane.get(pid)
    status = (_field(row, "agent_status") or _field(ag, "agent_status")).strip().lower()
    if opts.shutdown_all:
        lbl = {"": "none"}.get(status, status)
        acc.pending.append((row, ag, f"shutdown-all: agent status {lbl}", None))
    else:
        _evaluate_worker(sweep, row, ag, status)


_IDLE = ",i|1|1,i|1|0,i|0|1,i|0|0,|1|1,|1|0,u|1|1,u|1|0,u|0|1,"


def _idle_like(
    sweep: Sweep, row: JsonObject, ag: JsonObject | None, status: str
) -> bool:
    ctx = sweep.env.idle_ctx
    did = clean_idle.dispatch_id_for_pane(ctx, row, ag)
    rec = clean_idle.dispatch_record_for_pane(ctx, row, ag, launch_id=did)
    ended = clean_idle.has_deleted_worktree(row, ag, rec)
    ended = ended or getattr(rec, "status", "") in {"merged", "reaped", "failed"}
    tag = {"idle": "i", "unknown": "u"}.get(status, status)
    return f",{tag}|{int(ag is None)}|{int(ended)}," in _IDLE


def _evaluate_worker(
    sweep: Sweep, row: JsonObject, ag: JsonObject | None, status: str
) -> None:
    opts, acc = sweep.opts, sweep.acc
    pid = _field(row, "pane_id")
    stale = (
        clean_wait.stale_disposition(sweep, row, ag)
        if opts.include_done and not opts.force and ag is not None
        else ""
    )
    if stale == clean_wait.STALE_ERROR_CLOSE:
        if not _held(sweep, row, ag, status):
            acc.pending.append((row, ag, stale, None))
    elif stale:
        acc.hold.hold_pane(pid, stale)
    elif status in _immediate_statuses(opts):
        if not _held(sweep, row, ag, status):
            pfx = "forced: " if opts.force else ""
            acc.pending.append((row, ag, f"{pfx}agent status {status}", None))
    elif _idle_like(sweep, row, ag, status) and opts.include_done:
        _evaluate_idle(row, ag, status, pid, sweep)
