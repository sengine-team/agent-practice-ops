"""Lift priority preemptions and auto-resume when triggering high-priority work completes."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    decide,
    division_pause,
    preempt_shared,
    preempt_state,
    preempt_store,
    runs,
    wake,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    from agent_ops.commands import Runner
    from agent_ops.preempt_store import PreemptedDispatch, PreemptionRecord

RESUMABLE = frozenset({"paused", "draining"})


@dataclass(frozen=True)
class ResumeResult:
    """Outcome of lifting one or more active preemptions."""

    resumed_ids: tuple[str, ...] = ()
    divisions: tuple[str, ...] = ()
    runs: tuple[str, ...] = ()
    dispatches: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def _resume_single_run(run_id: str, moment: float) -> bool:
    with runs.locked_run(run_id) as saved:
        if saved is None or saved.status not in RESUMABLE:
            return False
        previous = saved.status
        saved.status = "running"
        saved.draining_since = None
        sessions = list(saved.sessions)
    for session_id in sessions:
        if runs.load_session(session_id) is None:
            continue
        with runs.locked_session(session_id) as state:
            if state.run_id == run_id:
                decide.owner_prompt(state, None, moment)
    runs.log_event("resume", run=run_id, by="preempt", previous=previous)
    return True


def _notify_dispatch_resume(disp: PreemptedDispatch, tag: str, body: str) -> str:
    if not disp.agent:
        return ""
    res = wake.wake_agent(
        disp.agent,
        body,
        division=f"dispatch:{disp.dispatch_id}",
        opts=wake.WakeOptions(key=f"preempt-resume:{tag}:{disp.dispatch_id}"),
    )
    return "" if res.outcome == "queued" else f"{disp.dispatch_id}: {res.detail}"


def _resume_removed(
    removed: Sequence[PreemptionRecord],
    remaining: Sequence[PreemptionRecord],
    moment: float,
) -> ResumeResult:
    if not removed:
        return ResumeResult()
    resumed_ids = tuple(rec.id for rec in removed)
    targets = preempt_shared.unheld_targets(removed, remaining)
    if targets.divisions:
        _ = division_pause.change(
            targets.divisions, pause=False, now=moment, preempted=True
        )
    resumed_runs = tuple(
        rid for rid in targets.run_ids if _resume_single_run(rid, moment)
    )
    tag = ",".join(resumed_ids)
    body = f"Preemption lifted ({tag}). You may resume work on your branch."
    notes = tuple(
        err
        for disp in targets.dispatches
        if (err := _notify_dispatch_resume(disp, tag, body))
    )
    resumed_disps = tuple(item.dispatch_id for item in targets.dispatches)
    runs.log_event(
        "preempt-resume",
        preemptions=list(resumed_ids),
        divisions=list(targets.divisions),
        runs=list(resumed_runs),
        dispatches=list(resumed_disps),
    )
    return ResumeResult(
        resumed_ids, targets.divisions, resumed_runs, resumed_disps, notes
    )


def resume_preempted(
    *,
    preemption_id: str = "",
    trigger_id: str = "",
    now: float | None = None,
) -> ResumeResult:
    """Lift matching preemptions (or all active preemptions) and resume held work."""
    moment = time.time() if now is None else now

    def pick(records: Sequence[PreemptionRecord]) -> list[str]:
        if preemption_id:
            return [rec.id for rec in records if rec.id == preemption_id]
        if trigger_id:
            return [rec.id for rec in records if rec.trigger_id == trigger_id]
        return [rec.id for rec in records]

    with preempt_store.lifecycle_lock():
        division_pause.require_readable()
        removed, remaining = preempt_store.pop_matching(pick)
        return _resume_removed(removed, remaining, moment)


def reconcile_completed(
    *,
    now: float | None = None,
    queued_ids: Collection[str] | None = None,
    queued_ids_fn: Callable[[], Collection[str]] | None = None,
    herdr: Runner | None = None,
) -> ResumeResult:
    """Auto-resume preemptions whose triggering work has finished, under store lock."""
    if not preempt_store.store_path().is_file():
        return ResumeResult()

    def pick_finished(records: Sequence[PreemptionRecord]) -> list[str]:
        if not records:
            return []
        active_queued = queued_ids_fn() if queued_ids_fn is not None else queued_ids
        return [
            rec.id
            for rec in records
            if preempt_state.is_trigger_finished(
                rec, queued_ids=active_queued, herdr=herdr
            )
        ]

    with preempt_store.lifecycle_lock():
        division_pause.require_readable()
        removed, remaining = preempt_store.pop_matching(pick_finished)
        return _resume_removed(removed, remaining, time.time() if now is None else now)
