"""Set-algebra helpers for overlapping and lifting priority preemption records."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import preempt_state, priority, runs

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.declare import Run
    from agent_ops.preempt_store import (
        PreemptedDispatch,
        PreemptedRun,
        PreemptionRecord,
    )
    from agent_ops.preempt_targets import PriorityContext


@dataclass(frozen=True)
class UnheldTargets:
    """Targets no longer held by any remaining preemption record."""

    divisions: tuple[str, ...]
    run_ids: tuple[str, ...]
    dispatches: tuple[PreemptedDispatch, ...]


def _shared_runs(
    existing: Sequence[PreemptionRecord],
    trigger_id: str,
    run_below: Callable[[Run], bool],
) -> tuple[PreemptedRun, ...]:
    run_map: dict[str, PreemptedRun] = {}
    for rec in existing:
        for item in rec.runs:
            if item.run_id == trigger_id or item.run_id in run_map:
                continue
            loaded = runs.load_run(item.run_id)
            if (
                loaded is not None
                and loaded.status in ("paused", "draining")
                and run_below(loaded)
            ):
                run_map[item.run_id] = item
    return tuple(run_map.values())


def _shared_dispatches(
    existing: Sequence[PreemptionRecord],
    ctx: PriorityContext,
    trigger_id: str,
) -> tuple[PreemptedDispatch, ...]:
    finished = preempt_state.finished_dispatch_ids()
    disp_map: dict[str, PreemptedDispatch] = {}
    for rec in existing:
        for item in rec.dispatches:
            if item.dispatch_id in finished or item.dispatch_id == trigger_id:
                continue
            repo_name = Path(item.repo).name if item.repo else ""
            if (
                priority.rank_for(repo_name, item.division, ctx.table, ctx.parents)
                > ctx.cutoff_rank
            ):
                disp_map[item.dispatch_id] = item
    return tuple(disp_map.values())


def shared_preempted(
    existing: Sequence[PreemptionRecord],
    ctx: PriorityContext,
    *,
    div_below: Callable[[str], bool],
    run_below: Callable[[Run], bool],
    trigger_id: str = "",
) -> tuple[tuple[str, ...], tuple[PreemptedRun, ...], tuple[PreemptedDispatch, ...]]:
    """Already-preempted targets still active and strictly below ``ctx.cutoff_rank``."""
    divs = tuple(
        sorted({div for rec in existing for div in rec.divisions if div_below(div)})
    )
    return (
        divs,
        _shared_runs(existing, trigger_id, run_below),
        _shared_dispatches(existing, ctx, trigger_id),
    )


def unheld_targets(
    removed: Sequence[PreemptionRecord], remaining: Sequence[PreemptionRecord]
) -> UnheldTargets:
    """Compute divisions, runs, and dispatches freed when ``removed`` records lift."""
    held_divs = {div for rec in remaining for div in rec.divisions}
    held_runs = {item.run_id for rec in remaining for item in rec.runs}
    held_disps = {item.dispatch_id for rec in remaining for item in rec.dispatches}
    divs = tuple(sorted({d for rec in removed for d in rec.divisions} - held_divs))
    run_ids = tuple(
        dict.fromkeys(
            item.run_id
            for rec in removed
            for item in rec.runs
            if item.run_id not in held_runs
        )
    )
    disp_map = {
        item.dispatch_id: item
        for rec in removed
        for item in rec.dispatches
        if item.dispatch_id not in held_disps
    }
    return UnheldTargets(divs, run_ids, tuple(disp_map.values()))
