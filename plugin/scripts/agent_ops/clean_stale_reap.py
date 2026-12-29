"""Reap finished worker panes whose agent exited over five minutes ago.

A pane held only for dirty or unmerged work, or for processes its agent left
behind, closes once the agent has been gone for ``STALE_AGENT_SECONDS``. Work
not already on the integration branch is saved under ``refs/archive/`` first,
and the division lead gets a notice naming the ref.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_archive,
    clean_dirty,
    clean_hold,
    clean_idle,
    clean_idle_store,
    clean_orphans,
    clean_receipt,
    clean_stale_guard,
    clean_stale_kept,
    clean_stale_report,
    clean_stale_save,
    clean_stale_store,
    cleanup,
    cleanup_events,
    dispatch_lock,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.clean_sweep import Sweep
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

type Notify = Callable[[str, str, str], object]

LIVE_CHILD = "live background task or child process"
_WORK_REASONS = (
    "uncommitted worktree changes",
    "cannot verify merge ancestry",
    "unmerged commits",
)


def _default_notify(division: str, key: str, body: str) -> object:
    from agent_ops import desk_notices

    return desk_notices.wake_notice(division, key, body, flush=True)


@dataclass(frozen=True)
class ReapHooks:
    """Process, signal and notice hooks, replaceable in tests."""

    session_procs: clean_orphans.SessionProcs = clean_orphans.proc_session_procs
    kill: clean_orphans.Killer = os.killpg
    notify: Notify = _default_notify


class _UnsavedError(RuntimeError):
    """A tree's work could not be archived; ``reason`` is the same each sweep."""

    def __init__(self, reason: str, division: str) -> None:
        super().__init__(reason)
        self.reason: str = reason
        self.division: str = division


@dataclass
class _Plan:
    pid: str
    reason: str
    groups: tuple[int, ...]
    rec: DispatchWorktree | None = None
    saved: clean_archive.WorkState | None = None
    notes: list[str] = field(default_factory=list)


def is_stale_reason(reason: str) -> bool:
    return any(map(reason.__contains__, (LIVE_CHILD, *_WORK_REASONS)))


def _plan(sweep: Sweep, pid: str, reason: str, row: JsonObject) -> _Plan | None:
    plan = _Plan(pid, reason, ())
    if reason == LIVE_CHILD:
        return plan
    ctx, agent = sweep.env.idle_ctx, sweep.env.agents_by_pane.get(pid)
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    rec = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    if rec is None or not rec.repo or not Path(rec.worktree).is_dir():
        return None
    # An unreadable store could not record the close, so nothing is closed.
    state = sweep.env.hold.state_dir
    if clean_stale_guard.batched(rec, sweep.env.hold.git) or clean_stale_store.damaged(
        state
    ):
        return None
    # Read the briefs again: one filed after the sweep began still protects work.
    if not cleanup_events.briefs_readable(state):
        return None
    waiting = clean_receipt.waiting_briefs(state)
    fresh = replace(sweep.env.hold, waiting=waiting)
    if rec.dispatch_id in waiting and not clean_hold.is_auto_reapable(
        fresh, rec, rec.dispatch_id
    ):
        return None
    plan.rec = rec
    return plan


def _reapable(sweep: Sweep, rec: DispatchWorktree) -> bool:
    """Ask the auto-reap rule again, from holds, records and briefs read now."""
    state, git = sweep.env.hold.state_dir, sweep.env.hold.git
    _, check = cleanup.auto_reap_checker(state, git, now=sweep.env.moment)
    return check(rec, rec.dispatch_id, clean_receipt.waiting_briefs(state))


def _save_work(sweep: Sweep, plan: _Plan, old: clean_stale_store.Kept | None) -> str:
    """Return the archive ref; empty means nothing needed saving."""
    rec, git = plan.rec, sweep.env.hold.git
    if rec is None:
        return ""
    if sweep.opts.dry_run:
        plan.notes.append(clean_stale_save.preview(git, rec))
        return ""
    found = clean_stale_save.save(
        git, rec, sweep.env.moment, clean_stale_store.prior(old)
    )
    if found is None:
        note = clean_archive.unsaved_note(rec.worktree)
        msg = f"could not archive {rec.dispatch_id} at {rec.worktree}{note}"
        raise _UnsavedError(msg, rec.division)
    plan.saved = found.state
    plan.notes.append(found.note)
    return found.ref


def _finish(
    sweep: Sweep, plan: _Plan, item: clean_stale_store.Kept, hooks: ReapHooks
) -> None:
    rec = plan.rec
    if rec is None:
        return
    hold = sweep.env.hold
    evidence = clean_stale_guard.Evidence(
        hold.state_dir,
        hold.git,
        sweep.herdr,
        plan.pid,
        plan.saved,
        partial(_reapable, sweep, rec),
    )
    clean_stale_guard.wait_for_exit(Path(rec.worktree))
    if why := clean_stale_guard.remove(rec, evidence):
        sweep.acc.errors.append(f"{plan.pid}: {why}")
        clean_stale_kept.keep(hold.state_dir, rec, item, why=why, notify=hooks.notify)
        return
    how = (
        f"closed stale worker pane {plan.pid} for {rec.dispatch_id} "
        f"({plan.reason}; agent gone over 5 minutes) and removed {rec.worktree}"
    )
    clean_stale_kept.report_removed(
        hold.state_dir, rec, item, how=how, notify=hooks.notify
    )


def _act(sweep: Sweep, plan: _Plan, hooks: ReapHooks) -> None:
    item, state = None, sweep.env.hold.state_dir
    old = clean_stale_store.load(state).get(plan.rec.dispatch_id) if plan.rec else None
    ref = _save_work(sweep, plan, old)
    if plan.rec is not None and not sweep.opts.dry_run:
        item = clean_stale_store.begin(state, plan.rec, ref, plan.saved)
    if plan.groups:
        if sweep.opts.dry_run:
            plan.notes.append(f"would terminate process groups {plan.groups}")
        else:
            sweep.acc.errors.extend(
                clean_orphans.terminate_groups(plan.groups, hooks.kill)
            )
            plan.notes.append(f"terminated orphaned process groups {plan.groups}")
    why = "; ".join([f"stale pane, agent exited: {plan.reason}", *plan.notes])
    hold = sweep.acc.hold
    close = clean_stale_store.Watched(sweep.herdr)
    if clean_dirty.attempt_close(replace(sweep, herdr=close), plan.pid, why):
        hold.held[:] = [p for p in hold.held if p != plan.pid]
        _ = hold.reasons.pop(plan.pid, None)
        if item is not None:
            _finish(sweep, plan, item, hooks)
    elif item is not None:
        keep = clean_stale_store.unclosed(item, old, timed_out=close.timed_out)
        clean_stale_store.put(state, item.dispatch, keep)


_LIVE_HOOKS = ReapHooks()


def reap_stale(
    sweep: Sweep, pane_rows: list[JsonObject], hooks: ReapHooks = _LIVE_HOOKS
) -> None:
    """Close local panes held for stale reasons once their agent is gone 5 minutes."""
    if any((sweep.env.machine, sweep.opts.shutdown_all, sweep.opts.force)):
        return
    # Ticks, the cleanup service and the garden can sweep at the same time.
    folder = sweep.env.hold.state_dir / "clean-stale-sweep"
    with dispatch_lock.tick_lock(folder) as locked:
        if locked:
            _reap(sweep, pane_rows, hooks)
        else:
            sweep.acc.dirty_lines.append(
                "stale worker panes left to another sweep that is running"
            )


def _close_stale(
    sweep: Sweep,
    row: JsonObject,
    pid: str,
    groups: tuple[int, ...],
    *,
    hooks: ReapHooks,
) -> None:
    """Save and close one stale pane; a failure is reported and keeps its tree."""
    state, plan = sweep.env.hold.state_dir, None
    try:
        reason = sweep.acc.hold.reasons[pid]
        if (plan := _plan(sweep, pid, reason, row)) is not None:
            plan.groups = groups
            _act(sweep, plan, hooks)
            if not sweep.opts.dry_run:
                clean_stale_report.pane_recovered(state, pid)
    except Exception as exc:  # one tree must not stop the sweep
        logging.getLogger(__name__).exception("closing stale pane %s failed", pid)
        sweep.acc.errors.append(f"{pid}: could not close or archive: {exc}")
        if not sweep.opts.dry_run:
            send = partial(clean_stale_kept.send, notify=hooks.notify)
            clean_stale_report.pane_failed(state, pid, exc, plan, send=send)


def _reap(sweep: Sweep, pane_rows: list[JsonObject], hooks: ReapHooks) -> None:
    sd, now = sweep.env.hold.state_dir, sweep.env.moment
    rows = {clean_idle_store.field(r, "pane_id"): r for r in pane_rows}
    seen, nxt = clean_orphans.load_tracker(sd), dict[str, float]()
    if not sweep.opts.dry_run:  # retry what an earlier sweep kept
        hold = sweep.env.hold
        found = cleanup_events.damaged_briefs(hold.state_dir)
        clean_stale_store.alert_once(
            hold.state_dir / "clean-damaged-briefs.json",
            clean_stale_report.damaged_brief_alerts(found),
            hooks.notify,
        )
        sweeper = clean_stale_kept.Sweeper(
            hold.state_dir,
            hold.git,
            sweep.herdr,
            sweep.env.moment,
            partial(_reapable, sweep),
            hooks.notify,
        )
        sweep.acc.errors.extend(clean_stale_kept.retry(sweeper))
    for pid, reason in list(sweep.acc.hold.reasons.items()):
        row = rows.get(pid)
        if row is None or pid in sweep.acc.closed or not is_stale_reason(reason):
            continue
        procs = clean_orphans.inspect(sweep.herdr, pid, hooks.session_procs)
        if not procs.agent_gone:
            continue
        nxt[pid] = since = seen.get(pid, now)
        if now - since < clean_orphans.STALE_AGENT_SECONDS:
            continue
        _close_stale(sweep, row, pid, procs.orphan_groups, hooks=hooks)
    if not sweep.opts.dry_run:
        clean_orphans.save_tracker(sd, nxt, now)
