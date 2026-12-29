"""Cleanly pause/drain lower-priority work streams at a safe checkpoint."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    division_pause,
    divisions,
    fleet,
    preempt_shared,
    preempt_store,
    preempt_targets,
    runs,
    wake,
)
from agent_ops.declare import DEFAULT_DRAIN_GRACE_S
from agent_ops.preempt_resume import ResumeResult as ResumeResult
from agent_ops.preempt_resume import reconcile_completed as reconcile_completed
from agent_ops.preempt_resume import resume_preempted as resume_preempted
from agent_ops.preempt_store import PreemptedDispatch, PreemptedRun, PreemptionRecord

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.declare import Run


@dataclass(frozen=True)
class PreemptOptions:
    """Parameters for one priority preemption pass."""

    below: str = "high"
    reason: str = ""
    trigger_id: str = ""
    exclude_division: str = ""
    grace_s: float = DEFAULT_DRAIN_GRACE_S
    dry_run: bool = False
    now: float | None = None
    herdr: Runner | None = None


@dataclass(frozen=True)
class PreemptResult:
    """Outcome of pausing/draining lower-priority work streams."""

    record: PreemptionRecord | None
    dry_run: bool = False
    reused: bool = False
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _TargetPlan:
    new_divs: tuple[str, ...]
    shared_divs: tuple[str, ...]
    new_runs: list[tuple[Run, str]]
    shared_runs: tuple[PreemptedRun, ...]
    new_disps: tuple[PreemptedDispatch, ...]
    shared_disps: tuple[PreemptedDispatch, ...]

    @property
    def empty(self) -> bool:
        return not (
            self.new_divs
            or self.shared_divs
            or self.new_runs
            or self.shared_runs
            or self.new_disps
            or self.shared_disps
        )


def _pause_single_run(run_id: str, reason: str, now: float) -> bool:
    with runs.locked_run(run_id) as saved:
        if saved is None or saved.status != "running":
            return False
        saved.status = "paused"
        sessions = list(saved.sessions)
    for session_id in sessions:
        if runs.load_session(session_id) is None:
            continue
        with runs.locked_session(session_id) as state:
            if state.run_id == run_id:
                state.paused_reason = reason
                state.paused_at = now
    runs.log_event("preempt-pause", run=run_id, reason=reason)
    return True


def pause_run(run_id: str, reason: str, now: float) -> bool:
    """Pause one ``running`` run and its bound sessions; False if not running."""
    return _pause_single_run(run_id, reason, now)


def _apply_run_pause(
    run: Run, action: str, opts: PreemptOptions, reason: str, moment: float
) -> tuple[PreemptedRun | None, str]:
    if action != "draining":
        paused = _pause_single_run(run.id, reason, moment)
        return (PreemptedRun(run.id, "paused"), "") if paused else (None, "")
    try:
        drained = fleet.drain(run.id, grace_s=opts.grace_s, now=moment)
    except fleet.FleetError as exc:
        return None, f"run {run.id}: skipped ({exc})"
    return (None, "") if drained.already else (PreemptedRun(run.id, "draining"), "")


def _notify_dispatch_pause(disp: PreemptedDispatch, key: str, body: str) -> str:
    if not disp.agent:
        return ""
    res = wake.wake_agent(
        disp.agent,
        body,
        division=f"dispatch:{disp.dispatch_id}",
        opts=wake.WakeOptions(key=key),
    )
    return "" if res.outcome == "queued" else f"{disp.dispatch_id}: {res.detail}"


def _apply_targets(
    opts: PreemptOptions,
    plan: _TargetPlan,
    context: tuple[int, str, float],
) -> PreemptResult:
    cutoff_rank, reason, moment = context
    notes: list[str] = []
    if plan.new_divs:
        _ = division_pause.change(plan.new_divs, pause=True, now=moment, preempted=True)
    paused_runs: list[PreemptedRun] = []
    for run, action in plan.new_runs:
        item, note = _apply_run_pause(run, action, opts, reason, moment)
        if item is not None:
            paused_runs.append(item)
        if note:
            notes.append(note)
    all_divs = tuple(sorted(set(plan.new_divs) | set(plan.shared_divs)))
    all_runs = (*plan.shared_runs, *paused_runs)
    all_disps = (*plan.shared_disps, *plan.new_disps)
    if not (all_divs or all_runs or all_disps):
        return PreemptResult(
            None, notes=tuple(notes) or ("No lower-priority work streams paused.",)
        )
    candidate = PreemptionRecord(
        id=divisions.make_id("p", moment),
        below=opts.below,
        cutoff_rank=cutoff_rank,
        reason=reason,
        created_at=moment,
        trigger_id=opts.trigger_id,
        divisions=all_divs,
        runs=all_runs,
        dispatches=all_disps,
    )
    record, created = preempt_store.append_record(candidate)
    if not created:
        return PreemptResult(record, reused=True, notes=tuple(notes))
    body = (
        f"Preempted ({record.id}) for {record.below}-priority work ({record.reason}). "
        "Finish your current edit, commit WIP on your branch (do not file a "
        "gate: pass brief), and stop cleanly. You will be resumed afterward."
    )
    notes.extend(
        err
        for disp in plan.new_disps
        if (
            err := _notify_dispatch_pause(
                disp, f"preempt:{record.id}:{disp.dispatch_id}", body
            )
        )
    )
    runs.log_event(
        "preempt",
        preemption=record.id,
        below=record.below,
        trigger=record.trigger_id,
        divisions=list(record.divisions),
        runs=[item.run_id for item in record.runs],
        dispatches=[item.dispatch_id for item in record.dispatches],
    )
    return PreemptResult(record, notes=tuple(notes))


def preempt_below(opts: PreemptOptions) -> PreemptResult:
    """Cleanly pause/drain divisions, runs, and local dispatches below ``opts.below``."""
    with preempt_store.lifecycle_lock():
        return apply_below(opts)


def apply_below(opts: PreemptOptions) -> PreemptResult:
    """Apply a preemption with the lifecycle lock already held."""
    ctx = preempt_targets.build_context(opts.below)
    moment = time.time() if opts.now is None else opts.now
    if not opts.dry_run:
        preempt_store.require_readable()
        division_pause.require_readable()
    reason = opts.reason.strip() or f"preempted for {opts.below}-priority work"
    existing = preempt_store.load_records()
    if opts.trigger_id:
        match = next((r for r in existing if r.trigger_id == opts.trigger_id), None)
        if match is not None:
            return PreemptResult(match, dry_run=opts.dry_run, reused=True)
    shared_divs, shared_runs, shared_disps = preempt_shared.shared_preempted(
        existing,
        ctx,
        div_below=lambda name: preempt_targets.division_below(
            name, ctx, opts.exclude_division
        ),
        run_below=lambda run: bool(preempt_targets.run_action(run, ctx)),
        trigger_id=opts.trigger_id,
    )
    exclude = {d.dispatch_id for d in shared_disps}
    if opts.trigger_id:
        exclude.add(opts.trigger_id)
    plan = _TargetPlan(
        new_divs=preempt_targets.lower_divisions(
            ctx, division_pause.paused(), exclude_division=opts.exclude_division
        ),
        shared_divs=shared_divs,
        new_runs=preempt_targets.lower_runs(ctx, opts.trigger_id),
        shared_runs=shared_runs,
        new_disps=preempt_targets.lower_dispatches(ctx, exclude, herdr=opts.herdr),
        shared_disps=shared_disps,
    )
    if plan.empty:
        return PreemptResult(
            None,
            dry_run=opts.dry_run,
            notes=("No active lower-priority work streams to pause.",),
        )
    if opts.dry_run:
        preview = PreemptionRecord(
            id="dry-run",
            below=opts.below,
            cutoff_rank=ctx.cutoff_rank,
            reason=reason,
            created_at=moment,
            trigger_id=opts.trigger_id,
            divisions=tuple(sorted(set(plan.new_divs) | set(plan.shared_divs))),
            runs=(
                *plan.shared_runs,
                *(PreemptedRun(run.id, action) for run, action in plan.new_runs),
            ),
            dispatches=(*plan.shared_disps, *plan.new_disps),
        )
        return PreemptResult(preview, dry_run=True)
    return _apply_targets(opts, plan, (ctx.cutoff_rank, reason, moment))
