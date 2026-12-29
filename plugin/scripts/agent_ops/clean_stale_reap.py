"""Reap finished worker panes whose agent exited over five minutes ago.

A pane held only for dirty or unmerged work, or for processes its agent left
behind, closes once the agent has been gone for ``STALE_AGENT_SECONDS``. Work
not already on the integration branch is saved under ``refs/archive/`` first,
and the division lead gets a notice naming the ref.
"""

from __future__ import annotations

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
    clean_stale_save,
    cleanup,
    cleanup_events,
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


@dataclass
class _Plan:
    pid: str
    reason: str
    groups: tuple[int, ...]
    rec: DispatchWorktree | None = None
    saved: clean_archive.WorkState | None = None
    notes: list[str] = field(default_factory=list)


def is_stale_reason(reason: str) -> bool:
    return reason == LIVE_CHILD or any(r in reason for r in _WORK_REASONS)


def _plan(sweep: Sweep, pid: str, reason: str, row: JsonObject) -> _Plan | None:
    plan = _Plan(pid, reason, ())
    if reason == LIVE_CHILD:
        return plan
    ctx, agent = sweep.env.idle_ctx, sweep.env.agents_by_pane.get(pid)
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    rec = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    if rec is None or not rec.repo or not Path(rec.worktree).is_dir():
        return None
    if clean_stale_guard.batched(rec, sweep.env.hold.git):
        return None
    # Read the briefs again: one filed after the sweep began still protects work.
    state = sweep.env.hold.state_dir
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


def _save_work(sweep: Sweep, plan: _Plan) -> tuple[bool, str]:
    """Return ``(ok, archive ref)``; an empty ref means nothing needed saving."""
    rec, git = plan.rec, sweep.env.hold.git
    if rec is None:
        return True, ""
    if sweep.opts.dry_run:
        plan.notes.append(clean_stale_save.preview(git, rec))
        return True, ""
    found = clean_stale_save.save(git, rec, sweep.env.moment)
    if found is None:
        sweep.acc.errors.append(f"{plan.pid}: could not archive {rec.dispatch_id}")
        return False, ""
    plan.saved = found.state
    plan.notes.append(found.note)
    return True, found.ref


def _finish(sweep: Sweep, plan: _Plan, ref: str, hooks: ReapHooks) -> None:
    rec = plan.rec
    if rec is None or sweep.opts.dry_run:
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
        kept = clean_stale_kept.Kept(rec.dispatch_id, ref, plan.saved)
        clean_stale_kept.keep(hold.state_dir, rec, kept, why=why, notify=hooks.notify)
        return
    if ref and rec.division:
        body = (
            f"agent-ops clean closed stale worker pane {plan.pid} for {rec.dispatch_id} "
            f"({plan.reason}; agent gone over 5 minutes) and removed {rec.worktree}. "
            f"Work saved at {ref} in {rec.repo}; restore with "
            f"`git -C {rec.repo} worktree add <dir> {ref}`."
        )
        _ = hooks.notify(rec.division, f"clean-reap:{rec.dispatch_id}", body)


def _act(sweep: Sweep, plan: _Plan, hooks: ReapHooks) -> None:
    ok, ref = _save_work(sweep, plan)
    if not ok:
        return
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
    if clean_dirty.attempt_close(sweep, plan.pid, why):
        hold.held[:] = [p for p in hold.held if p != plan.pid]
        _ = hold.reasons.pop(plan.pid, None)
        _finish(sweep, plan, ref, hooks)


def _follow_up(sweep: Sweep, hooks: ReapHooks) -> None:
    """Alert on unreadable briefs and retry worktrees an earlier sweep kept."""
    hold = sweep.env.hold
    clean_stale_kept.alert_damaged_briefs(hold.state_dir, hooks.notify)
    sweeper = clean_stale_kept.Sweeper(
        hold.state_dir,
        hold.git,
        sweep.herdr,
        sweep.env.moment,
        partial(_reapable, sweep),
        hooks.notify,
    )
    sweep.acc.errors.extend(clean_stale_kept.retry(sweeper))


def reap_stale(
    sweep: Sweep, pane_rows: list[JsonObject], hooks: ReapHooks | None = None
) -> None:
    """Close local panes held for stale reasons once their agent is gone 5 minutes."""
    if sweep.env.machine or sweep.opts.shutdown_all or sweep.opts.force:
        return
    hooks = hooks or ReapHooks()
    sd, now = sweep.env.hold.state_dir, sweep.env.moment
    rows = {clean_idle_store.field(r, "pane_id"): r for r in pane_rows}
    seen, nxt = clean_orphans.load_tracker(sd), dict[str, float]()
    if not sweep.opts.dry_run:
        _follow_up(sweep, hooks)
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
        if (plan := _plan(sweep, pid, reason, row)) is not None:
            plan.groups = procs.orphan_groups
            _act(sweep, plan, hooks)
    if not sweep.opts.dry_run:
        clean_orphans.save_tracker(sd, nxt, now)
