"""Reap finished worker panes whose agent exited over five minutes ago.

A pane held only for dirty or unmerged work, or for processes its agent left
behind, closes once the agent has been gone for ``STALE_AGENT_SECONDS``. Work
not already on the integration branch is saved under ``refs/archive/`` first,
and the division lead gets a notice naming the ref.

``agent_ops.clean_stale_panes`` calls ``reap_stale`` with the panes it held
and a ``StaleSweep``. Nothing here reads or changes that sweep's own state.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_archive,
    clean_idle,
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
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

type Notify = Callable[[str, str, str], object]
type AutoReap = Callable[[DispatchWorktree, str, Mapping[str, str]], bool]


def _default_notify(division: str, key: str, body: str) -> object:
    from agent_ops import desk_notices

    return desk_notices.wake_notice(division, key, body, flush=True)


@dataclass(frozen=True)
class ReapHooks:
    """Process, signal and notice hooks, replaceable in tests."""

    session_procs: clean_orphans.SessionProcs = clean_orphans.proc_session_procs
    kill: clean_orphans.Killer = os.killpg
    notify: Notify = _default_notify


@dataclass(frozen=True)
class StalePane:
    """A pane the sweep held for a reason that goes stale once its agent exits."""

    pane_id: str
    row: JsonObject
    agent: JsonObject | None
    reason: str
    child_only: bool  # held only for a leftover process, so no work is at stake


@dataclass(frozen=True)
class StaleSweep:
    """All that this module needs from the sweep that held the panes."""

    herdr: Runner
    git: Runner
    state_dir: Path
    moment: float
    dry_run: bool
    idle_ctx: clean_idle.IdleContext
    auto_reap: AutoReap | None  # whether proven work outranks the waiting briefs
    # Close a pane through this runner and record it as closed, or report why not.
    close: Callable[[Runner, str, str], bool]
    error: Callable[[str], None]
    note: Callable[[str], None]


class _UnsavedError(RuntimeError):
    """A tree's work could not be archived; ``reason`` is the same each sweep."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason: str = reason


@dataclass
class _Plan:
    pane: StalePane
    groups: tuple[int, ...]
    rec: DispatchWorktree | None = None
    saved: clean_archive.WorkState | None = None
    notes: list[str] = field(default_factory=list)


def _plan(sweep: StaleSweep, pane: StalePane, groups: tuple[int, ...]) -> _Plan | None:
    if pane.child_only:
        return _Plan(pane, groups)
    ctx, row, agent = sweep.idle_ctx, pane.row, pane.agent
    _, rec = clean_idle.dispatch_for_pane(ctx, row, agent)
    if rec is None or not rec.repo or not Path(rec.worktree).is_dir():
        return None
    # An unreadable store could not record the close, so nothing is closed.
    state = sweep.state_dir
    if clean_stale_guard.batched(rec, sweep.git) or clean_stale_store.damaged(state):
        return None
    # Read the briefs again: one filed after the sweep began still protects work.
    if not cleanup_events.briefs_readable(state):
        return None
    waiting = clean_receipt.waiting_briefs(state)
    did, auto = rec.dispatch_id, sweep.auto_reap
    if did in waiting and (auto is None or not auto(rec, did, waiting)):
        return None
    return _Plan(pane, groups, rec)


def _reapable(sweep: StaleSweep, rec: DispatchWorktree) -> bool:
    """Ask the auto-reap rule again, from holds, records and briefs read now."""
    state = sweep.state_dir
    _, check = cleanup.auto_reap_checker(state, sweep.git, now=sweep.moment)
    return check(rec, rec.dispatch_id, clean_receipt.waiting_briefs(state))


def _save_work(
    sweep: StaleSweep, plan: _Plan, old: clean_stale_store.Kept | None
) -> str:
    """Return the archive ref; empty means nothing needed saving."""
    rec, git = plan.rec, sweep.git
    if rec is None:
        return ""
    if sweep.dry_run:
        plan.notes.append(clean_stale_save.preview(git, rec))
        return ""
    found = clean_stale_save.save(git, rec, sweep.moment, clean_stale_store.prior(old))
    if found is None:
        note = clean_archive.unsaved_note(rec.worktree)
        msg = f"could not archive {rec.dispatch_id} at {rec.worktree}{note}"
        raise _UnsavedError(msg)
    plan.saved = found.state
    plan.notes.append(found.note)
    return found.ref


def _finish(
    sweep: StaleSweep, plan: _Plan, item: clean_stale_store.Kept, hooks: ReapHooks
) -> None:
    rec, pid, state = plan.rec, plan.pane.pane_id, sweep.state_dir
    if rec is None:
        return
    evidence = clean_stale_guard.Evidence(
        state, sweep.git, sweep.herdr, pid, plan.saved, partial(_reapable, sweep, rec)
    )
    clean_stale_guard.wait_for_exit(Path(rec.worktree))
    if why := clean_stale_guard.remove(rec, evidence):
        sweep.error(f"{pid}: {why}")
        clean_stale_kept.keep(state, rec, item, why=why, notify=hooks.notify)
        return
    how = (
        f"closed stale worker pane {pid} for {rec.dispatch_id} "
        f"({plan.pane.reason}; agent gone over 5 minutes) and removed {rec.worktree}"
    )
    clean_stale_kept.report_removed(state, rec, item, how=how, notify=hooks.notify)


def _act(sweep: StaleSweep, plan: _Plan, hooks: ReapHooks) -> None:
    item, state = None, sweep.state_dir
    old = clean_stale_store.load(state).get(plan.rec.dispatch_id) if plan.rec else None
    ref = _save_work(sweep, plan, old)
    if plan.rec is not None and not sweep.dry_run:
        item = clean_stale_store.begin(state, plan.rec, ref, plan.saved)
    if plan.groups:
        if sweep.dry_run:
            plan.notes.append(f"would terminate process groups {plan.groups}")
        else:
            for failed in clean_orphans.terminate_groups(plan.groups, hooks.kill):
                sweep.error(failed)
            plan.notes.append(f"terminated orphaned process groups {plan.groups}")
    why = "; ".join([f"stale pane, agent exited: {plan.pane.reason}", *plan.notes])
    herdr = clean_stale_store.Watched(sweep.herdr)
    if sweep.close(herdr, plan.pane.pane_id, why):
        if item is not None:
            _finish(sweep, plan, item, hooks)
    elif item is not None:
        keep = clean_stale_store.unclosed(item, old, timed_out=herdr.timed_out)
        clean_stale_store.put(state, item.dispatch, keep)


def reap_stale(sweep: StaleSweep, panes: Sequence[StalePane], hooks: ReapHooks) -> None:
    """Close the held ``panes`` whose agent has been gone for 5 minutes."""
    # Ticks, the cleanup service and the garden can sweep at the same time.
    with dispatch_lock.tick_lock(sweep.state_dir / "clean-stale-sweep") as locked:
        if locked:
            _reap(sweep, panes, hooks)
        else:
            sweep.note("stale worker panes left to another sweep that is running")


def _close_stale(
    sweep: StaleSweep, pane: StalePane, groups: tuple[int, ...], hooks: ReapHooks
) -> None:
    """Save and close one stale pane; a failure is reported and keeps its tree."""
    state, pid, plan = sweep.state_dir, pane.pane_id, None
    try:
        if (plan := _plan(sweep, pane, groups)) is not None:
            _act(sweep, plan, hooks)
            if not sweep.dry_run:
                clean_stale_report.pane_recovered(state, pid)
    except Exception as exc:  # one tree must not stop the sweep
        logging.getLogger(__name__).exception("closing stale pane %s failed", pid)
        sweep.error(f"{pid}: could not close or archive: {exc}")
        if not sweep.dry_run:
            send = partial(clean_stale_kept.send, notify=hooks.notify)
            clean_stale_report.pane_failed(state, pid, exc, plan, send=send)


def _reap(sweep: StaleSweep, panes: Sequence[StalePane], hooks: ReapHooks) -> None:
    state, now = sweep.state_dir, sweep.moment
    seen, nxt = clean_orphans.load_tracker(state), dict[str, float]()
    if not sweep.dry_run:  # retry what an earlier sweep kept
        clean_stale_kept.alert_damaged_briefs(state, hooks.notify)
        sweeper = clean_stale_kept.Sweeper(
            state, sweep.git, sweep.herdr, now, partial(_reapable, sweep), hooks.notify
        )
        for why in clean_stale_kept.retry(sweeper):
            sweep.error(why)
    for pane in panes:
        pid = pane.pane_id
        procs = clean_orphans.inspect(sweep.herdr, pid, hooks.session_procs)
        if not procs.agent_gone:
            continue
        nxt[pid] = since = seen.get(pid, now)
        if now - since < clean_orphans.STALE_AGENT_SECONDS:
            continue
        _close_stale(sweep, pane, procs.orphan_groups, hooks)
    if not sweep.dry_run:
        clean_orphans.save_tracker(state, nxt, now)
