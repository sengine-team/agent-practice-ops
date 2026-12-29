"""Deterministic T0 dispatcher (``agent-ops tick``) and delivery-verified wakes."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    division_pause,
    integrate,
    ledger,
    ops_telemetry,
    unit_scope,
    units,
    wake,
    worker_slots,
)
from agent_ops.commands import make_runner
from agent_ops.dispatch_batch import (
    PENDING_SPAWN_WINDOW_S,
)
from agent_ops.dispatch_batch import route_host as route_host
from agent_ops.dispatch_batch import unit_host as unit_host
from agent_ops.dispatch_lock import TICK_LOCK as TICK_LOCK
from agent_ops.dispatch_lock import reconcile_landing as reconcile_landing
from agent_ops.dispatch_lock import tick_lock
from agent_ops.dispatch_wake import (
    WAKE_FILE,
    backlog_fingerprint,
)
from agent_ops.runs import all_runs, load_run
from agent_ops.tiers import is_read_only_mode

if TYPE_CHECKING:
    from agent_ops.commands import CommandResult, Runner
    from agent_ops.declare import Run

from agent_ops.dispatch_pass import Ctx as _Ctx
from agent_ops.dispatch_pass import TickOptions as TickOptions
from agent_ops.dispatch_pass import TickResult as TickResult
from agent_ops.dispatch_pass import dispatch_pass as _dispatch_pass

__all__ = [
    "PENDING_SPAWN_WINDOW_S",
    "WAKE_FILE",
    "TickOptions",
    "TickResult",
    "backlog_fingerprint",
    "tick",
]


def _integrate_done(ctx: _Ctx, plan_units: units.Units) -> tuple[tuple[str, ...], bool]:
    if ctx.opts.dry_run or not any(
        u.status == "done" and not is_read_only_mode(u.mode) for u in plan_units.units
    ):
        return (), False
    results = integrate.integrate(
        ctx.repo, ctx.run.id, keep_going=True, now=ctx.now, git=ctx.opts.git
    )
    return tuple(r.unit for r in results if r.outcome == "merged"), bool(results)


def _tick_locked(
    ctx: _Ctx,
) -> TickResult | tuple[units.PlanState, tuple[str, ...], Runner]:
    if not unit_scope.ready(ctx.repo, ctx.run.id):
        return TickResult()
    if ledger.external_units(ledger.read(ctx.folder)):
        return TickResult(external_hold=True)
    state = units.plan_state(ctx.repo, ctx.run.id)
    if state.held:
        return TickResult(held=state.held)
    assert state.units is not None
    git = ctx.opts.git or make_runner("git")
    with ops_telemetry.measure("tick-step", "integrate"):
        integrated, ran_integrate = _integrate_done(ctx, state.units)
    if ran_integrate:
        state = units.plan_state(ctx.repo, ctx.run.id)
        if state.held:
            return TickResult(integrated=integrated, held=state.held)
    if worker_slots.capped(state) and not ctx.opts.dry_run:
        return (state, integrated, git)
    with ops_telemetry.measure("tick-step", "dispatch-pass"):
        return _dispatch_pass(ctx, state, integrated, git)


def tick(
    repo: Path,
    run_id: str,
    now: float,
    opts: TickOptions | None = None,
) -> TickResult:
    """Execute one deterministic T0 dispatch pass for ``run_id``."""
    wake.escalate_stale_messages(escalate=False, now=now)
    run = load_run(run_id)
    folder = units.units_dir(repo, run_id)
    if (
        run is None
        or folder is None
        or run.status != "running"
        or run.draining_since is not None
        or now >= run.deadline
    ):
        return TickResult()
    with tick_lock(folder) as locked:
        if not locked:
            return TickResult(skipped_locked=True)
        ctx = _Ctx(repo, run, folder, now, opts or TickOptions())
        prepared = _tick_locked(ctx)
    if isinstance(prepared, TickResult):
        return prepared
    return _dispatch_pass(ctx, *prepared)


def stale_lines(now: float, *, escalate: bool) -> tuple[str, ...]:
    return wake.stale_message_lines(escalate=escalate, now=now)


def tick_summary(run: Run, now: float, opts: TickOptions) -> str:
    assert run.units_repo is not None
    res = tick(Path(run.units_repo), run.id, now, opts)
    stale = stale_lines(now, escalate=False)
    if res.skipped_locked:
        text = f"Run {run.id}: tick already running; skipped."
    elif res.external_hold:
        text = (
            f"Run {run.id}: external landings require manual completion; tick skipped."
        )
    else:
        parts = [
            f"integrated={len(res.integrated)}",
            f"spawned={len(res.spawned)}",
            f"consult_needed={len(res.consult_needed)}",
            f"liveness_idle={res.liveness_idle}",
            f"wake_delivered={res.wake_delivered}",
        ]
        if res.held:
            parts.append(f"held: {res.held}")
        if res.closed:
            verb = "would close" if opts.dry_run else "closed"
            parts.append(f"{verb} (approved units finished)")
        text = f"Run {run.id}: tick " + " ".join(parts)
    return text if not stale else text + "\n" + "\n".join(stale)


def schedule_ticks(now: float) -> CommandResult:
    """Queue all eligible runs and finished build dispatches with systemd."""
    _ = stale_lines(now, escalate=True)
    services = [
        f"agent-ops-tick-run@{run.id}.service"
        for run in division_pause.unpaused(all_runs())
        if run.status == "running"
        and run.draining_since is None
        and run.units_repo
        and now < run.deadline
    ]
    start = make_runner("systemctl", seconds=10.0)
    cmd = [
        "--user",
        "start",
        "--no-block",
        *services,
        "agent-ops-tick-dispatches.service",
    ]
    return start(cmd)
