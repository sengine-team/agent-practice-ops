"""Dispatch pass."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    claims,
    herdr_launch,
    integration,
    run_completion,
    skeleton_stall,
    thrash,
    units,
    worker_slots,
)
from agent_ops.commands import make_runner
from agent_ops.dispatch_batch import (
    BatchSpawn,
    active_writable_count,
    spawn_ready,
)
from agent_ops.dispatch_wake import (
    WakeRequest,
    evaluate_wake,
)
from agent_ops.runs import log_event
from agent_ops.titles import run_title

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.declare import Run
    from agent_ops.run_policy import RunPolicy
    from agent_ops.tiers import Tier, TierTarget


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
    external_hold: bool = False
    held: str = ""


@dataclass(frozen=True)
class Ctx:
    repo: Path
    run: Run
    folder: Path
    now: float
    opts: TickOptions


def _partition_claimable(
    ctx: Ctx, state: units.PlanState, merged: frozenset[str], effective: units.Units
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


def _finished_result(
    ctx: Ctx,
    state: units.PlanState,
    merged: frozenset[str],
    integrated: tuple[str, ...],
) -> TickResult | None:
    if not state.finite_work_finished(merged):
        return None
    if (
        not ctx.opts.dry_run
        and not claims.live_units(ctx.repo, ctx.run.id, ctx.now) - merged
    ):
        run_completion.offer_completed_run(ctx.repo, ctx.run.id, ctx.folder, ctx.now)
    return TickResult(
        integrated=integrated,
        closed=run_completion.close_finished(
            ctx.run, state, merged, ctx.now, dry_run=ctx.opts.dry_run
        ),
    )


def capacity(
    ctx: Ctx,
    state: units.PlanState,
    active_claims: set[str],
    merged: frozenset[str],
    ready: list[units.Unit],
) -> tuple[int, list[units.Unit], RunPolicy | None]:
    assert state.units is not None
    policy = state.units.run_policy
    active = active_writable_count(
        ctx.folder, ctx.now, state.units, active_claims, merged
    )
    if policy is None or not policy.max_workers:
        return active, ready, policy
    try:
        reserved = worker_slots.pending(ctx.run.id, ctx.folder)
    except (ValueError, OSError):
        return policy.max_workers, ready, policy
    active = max(active, len(reserved))
    if ctx.opts.dry_run:
        ready = [row for row in ready if row.id not in reserved]
    return active, ready, policy


def dispatch_pass(
    ctx: Ctx, state: units.PlanState, integrated: tuple[str, ...], git: Runner
) -> TickResult:
    assert state.units is not None
    assert state.approval is not None
    merged = integration.merged_units(ctx.repo, ctx.run.id)
    if finished := _finished_result(ctx, state, merged, integrated):
        return finished
    herdr = ctx.opts.herdr or make_runner("herdr")
    recoverable = {
        row.id for row in state.units.units if row.status in ("todo", "claimed")
    } - merged
    active_claims = claims.tick_claim_units(
        claims.TickClaims(ctx.repo, ctx.run.id, ctx.now, recoverable, ctx.opts.dry_run),
        herdr,
    )
    effective = claims.effective_units(state.units, active_claims)
    ready_rows, consult_needed = _partition_claimable(ctx, state, merged, effective)
    active, ready_rows, policy = capacity(ctx, state, active_claims, merged, ready_rows)
    cap = policy.max_workers if policy else None
    spawned = spawn_ready(
        BatchSpawn(
            repo=ctx.repo,
            run_id=ctx.run.id,
            ready=ready_rows,
            slots=max(0, (claims.MAX_WORKERS if cap is None else cap) - active),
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
            codex_config=tuple(ctx.run.codex_config),
        )
    )
    req = WakeRequest(
        ctx.repo,
        ctx.run,
        ctx.folder,
        ctx.now,
        active,
        spawned,
        len(ready_rows),
        consult_needed,
        policy,
        ctx.opts.wake,
        ctx.opts.dry_run,
        ctx.opts.collie,
        ctx.opts.notify,
        ctx.opts.herdr,
    )
    stall = skeleton_stall.handle_tick(
        req,
        skeleton_stall.UnitSnapshot(state, effective, merged),
        run_title(ctx.run),
        log_event,
    )
    tripped = thrash.handle_tick(req, policy, run_title(ctx.run), log_event)
    if tripped is not None and not ctx.opts.dry_run:
        return TickResult(integrated, spawned, tuple(consult_needed))
    idle, delivered, bfp = evaluate_wake(req, stall=stall)
    return TickResult(
        integrated, spawned, tuple(consult_needed), idle, delivered, backlog_fp=bfp
    )
