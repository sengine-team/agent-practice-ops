"""Deterministic T0 dispatcher (``agent-ops tick``) and delivery-verified wakes."""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    claims,
    herdr_launch,
    integrate,
    integration,
    run_completion,
    units,
)
from agent_ops.commands import make_runner
from agent_ops.dispatch_batch import (
    PENDING_SPAWN_WINDOW_S,
    BatchSpawn,
    active_writable_count,
    spawn_ready,
)
from agent_ops.dispatch_batch import route_host as route_host
from agent_ops.dispatch_batch import unit_host as unit_host
from agent_ops.dispatch_wake import (
    WAKE_FILE,
    WakeRequest,
    backlog_fingerprint,
    evaluate_wake,
)
from agent_ops.runs import FILE_MODE, all_runs, load_run
from agent_ops.tiers import Tier, TierTarget, is_read_only_mode

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from agent_ops.commands import CommandResult, Runner
    from agent_ops.declare import Run

__all__ = [
    "PENDING_SPAWN_WINDOW_S",
    "WAKE_FILE",
    "TickOptions",
    "TickResult",
    "backlog_fingerprint",
    "tick",
]

TICK_LOCK = "tick.lock"


@dataclass(frozen=True)
class TickOptions:
    """Optional runners and flags for one deterministic ``tick`` pass."""

    dry_run: bool = False
    wake: bool = False
    tiers: Mapping[Tier, tuple[TierTarget, ...]] | None = None
    permission_for: Callable[[str, int], str | herdr_launch.PermSpec] | None = None
    herdr: Runner | None = None
    git: Runner | None = None
    collie: Runner | None = None
    notify: Runner | None = None
    quota_runner: Runner | None = None
    environ: Mapping[str, str] | None = None


@dataclass(frozen=True)
class TickResult:
    """Summary of one deterministic ``tick`` pass."""

    integrated: tuple[str, ...] = ()
    spawned: tuple[str, ...] = ()
    consult_needed: tuple[str, ...] = ()
    liveness_idle: bool = False
    wake_delivered: bool = False
    skipped_locked: bool = False
    backlog_fp: str = ""
    closed: bool = False


@dataclass(frozen=True)
class _Ctx:
    repo: Path
    run: Run
    folder: Path
    now: float
    opts: TickOptions


@contextmanager
def _try_tick_lock(folder: Path) -> Generator[bool]:
    """Acquire a non-blocking exclusive lock on ``tick.lock``."""
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / TICK_LOCK, os.O_RDWR | os.O_CREAT, FILE_MODE)
    locked = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            locked = False
        yield locked
    finally:
        if locked:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _partition_claimable(
    ctx: _Ctx, state: units.PlanState, merged: frozenset[str], effective: units.Units
) -> tuple[list[units.Unit], list[str]]:
    assert state.approval is not None
    approval = state.approval
    ids = (
        set(units.claimable(effective, ctx.now, approval, merged, state.done)) - merged
    )
    ready: list[units.Unit] = []
    consult_needed: list[str] = []
    for row in effective.units:
        if row.id not in ids:
            continue
        needs = units.needs_consult(ctx.repo, ctx.run.id, row, approval.plan_sha)
        if needs and not units.consult_satisfied(
            ctx.repo, ctx.run.id, row.id, approval.plan_sha
        ):
            consult_needed.append(row.id)
        else:
            ready.append(row)
    return ready, consult_needed


def _integrate_done(ctx: _Ctx, plan_units: units.Units) -> tuple[str, ...]:
    if ctx.opts.dry_run:
        return ()
    has_done = any(
        u.status == "done" and not is_read_only_mode(u.mode) for u in plan_units.units
    )
    if not has_done:
        return ()
    results = integrate.integrate(
        ctx.repo, ctx.run.id, keep_going=True, now=ctx.now, git=ctx.opts.git
    )
    return tuple(r.unit for r in results if r.outcome == "merged")


def _dispatch_pass(
    ctx: _Ctx, state: units.PlanState, integrated: tuple[str, ...], git: Runner
) -> TickResult:
    assert state.units is not None
    assert state.approval is not None
    merged = integration.merged_units(ctx.repo, ctx.run.id)
    if state.finite_work_finished(merged):
        return TickResult(
            integrated=integrated,
            closed=run_completion.close_finished(
                ctx.run, state, merged, ctx.now, dry_run=ctx.opts.dry_run
            ),
        )
    herdr = ctx.opts.herdr or make_runner("herdr")
    recoverable = {
        row.id for row in state.units.units if row.status in ("todo", "claimed")
    } - merged
    active_claims = claims.tick_claim_units(
        ctx.repo, ctx.run.id, ctx.now, recoverable, herdr
    )
    effective = claims.effective_units(state.units, active_claims)
    ready_rows, consult_needed = _partition_claimable(ctx, state, merged, effective)
    policy = state.units.run_policy
    cap = (
        policy.max_workers
        if policy and policy.max_workers is not None
        else claims.MAX_WORKERS
    )
    active = active_writable_count(
        ctx.folder, ctx.now, effective, active_claims, merged
    )
    spawned = spawn_ready(
        BatchSpawn(
            repo=ctx.repo,
            run_id=ctx.run.id,
            ready=ready_rows,
            slots=max(0, cap - active),
            now=ctx.now,
            dry_run=ctx.opts.dry_run,
            tiers=ctx.opts.tiers,
            permission_for=ctx.opts.permission_for,
            herdr=herdr,
            git=git,
            quota_runner=ctx.opts.quota_runner,
            environ=ctx.opts.environ,
            worker_kind=ctx.run.worker_kind,
            worker_model=ctx.run.worker_model,
        )
    )
    idle, delivered, bfp = evaluate_wake(
        WakeRequest(
            repo=ctx.repo,
            run=ctx.run,
            folder=ctx.folder,
            now=ctx.now,
            active_writable=active,
            spawned=spawned,
            ready_count=len(ready_rows),
            consult_needed=consult_needed,
            policy=policy,
            wake=ctx.opts.wake,
            dry_run=ctx.opts.dry_run,
            collie=ctx.opts.collie,
            notify=ctx.opts.notify,
        )
    )
    return TickResult(
        integrated=integrated,
        spawned=spawned,
        consult_needed=tuple(consult_needed),
        liveness_idle=idle,
        wake_delivered=delivered,
        backlog_fp=bfp,
    )


def _tick_locked(ctx: _Ctx) -> TickResult:
    state = units.plan_state(ctx.repo, ctx.run.id)
    if state.held:
        return TickResult()
    assert state.units is not None
    git = ctx.opts.git or make_runner("git")
    integrated = _integrate_done(ctx, state.units)
    if integrated:
        state = units.plan_state(ctx.repo, ctx.run.id)
        if state.held:
            return TickResult(integrated=integrated)
    return _dispatch_pass(ctx, state, integrated, git)


def tick(
    repo: Path,
    run_id: str,
    now: float,
    opts: TickOptions | None = None,
) -> TickResult:
    """Execute one deterministic T0 dispatch pass for ``run_id``."""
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
    with _try_tick_lock(folder) as locked:
        if not locked:
            return TickResult(skipped_locked=True)
        return _tick_locked(_Ctx(repo, run, folder, now, opts or TickOptions()))


def tick_summary(run: Run, now: float, opts: TickOptions) -> str:
    """Tick one run and format its result for the CLI."""
    assert run.units_repo is not None
    res = tick(Path(run.units_repo), run.id, now, opts)
    if res.skipped_locked:
        return f"Run {run.id}: tick already running; skipped."
    parts = [
        f"integrated={len(res.integrated)}",
        f"spawned={len(res.spawned)}",
        f"consult_needed={len(res.consult_needed)}",
        f"liveness_idle={res.liveness_idle}",
        f"wake_delivered={res.wake_delivered}",
    ]
    if res.closed:
        parts.append(
            "would close (approved units finished)"
            if opts.dry_run
            else "closed (approved units finished)"
        )
    return f"Run {run.id}: tick " + " ".join(parts)


def schedule_ticks(now: float) -> CommandResult:
    """Queue all eligible runs and finished build dispatches with systemd."""
    services = [
        f"agent-ops-tick-run@{run.id}.service"
        for run in all_runs()
        if run.status == "running"
        and run.draining_since is None
        and run.units_repo
        and now < run.deadline
    ]
    start = make_runner("systemctl", seconds=10.0)
    return start(
        [
            "--user",
            "start",
            "--no-block",
            *services,
            "agent-ops-tick-dispatches.service",
        ]
    )
