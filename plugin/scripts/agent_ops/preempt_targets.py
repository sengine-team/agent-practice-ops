"""Discover lower-priority divisions, runs, and local dispatches below a cutoff."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    division_pause,
    divisions,
    preempt_codec,
    preempt_state,
    priority,
    runs,
)
from agent_ops.preempt_store import PreemptedDispatch

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from agent_ops.commands import Runner
    from agent_ops.declare import Run
    from agent_ops.jsontypes import JsonObject


@dataclass(frozen=True)
class PriorityContext:
    """Resolved division topology and priority table for one preemption pass."""

    cutoff_rank: int
    known: Mapping[str, divisions.Division]
    table: Mapping[str, int]
    parents: Mapping[str, str | None]


def build_context(below: str) -> PriorityContext:
    """Build a ``PriorityContext`` from configured divisions and ``[priority]``."""
    if below not in priority.LEVELS:
        raise ValueError(f"unknown priority level: {below!r}")
    known = divisions.load_divisions()
    parents = {name: div.parent for name, div in known.items()}
    return PriorityContext(
        cutoff_rank=priority.LEVELS[below],
        known=known,
        table=priority.load_table(),
        parents=parents,
    )


def division_below(name: str, ctx: PriorityContext, exclude_division: str = "") -> bool:
    """Whether configured division ``name`` is strictly below ``ctx.cutoff_rank``."""
    if not name or name in (divisions.OVERSEE_DIVISION, exclude_division):
        return False
    return priority.rank_for("", name, ctx.table, ctx.parents) > ctx.cutoff_rank


def lower_divisions(
    ctx: PriorityContext,
    already_paused: frozenset[str],
    *,
    exclude_division: str = "",
) -> tuple[str, ...]:
    """Configured unpaused divisions ranked strictly below ``ctx.cutoff_rank``."""
    return tuple(
        name
        for name in sorted(ctx.known)
        if name not in already_paused and division_below(name, ctx, exclude_division)
    )


def run_action(run: Run, ctx: PriorityContext) -> str:
    """Return ``draining`` or ``paused`` if ``run`` is below cutoff, else empty."""
    div = division_pause.run_division(run, known=ctx.known)
    if div == divisions.OVERSEE_DIVISION:
        return ""
    repo_raw = run.units_repo or next(iter(run.repos), "")
    repo_name = Path(repo_raw).name if repo_raw else ""
    if priority.rank_for(repo_name, div, ctx.table, ctx.parents) <= ctx.cutoff_rank:
        return ""
    return "draining" if run.units_repo is not None else "paused"


def lower_runs(ctx: PriorityContext, trigger_id: str) -> list[tuple[Run, str]]:
    """Running runs strictly below ``ctx.cutoff_rank``, paired with drain/pause action."""
    found: list[tuple[Run, str]] = []
    for run in runs.all_runs():
        if run.status != "running" or run.id == trigger_id:
            continue
        if action := run_action(run, ctx):
            found.append((run, action))
    return found


def _skip_dispatch(row: JsonObject, did: str, finished: frozenset[str]) -> bool:
    field = preempt_codec.text_field
    if not did or did in finished or not field(row, "pane"):
        return True
    if (
        field(row, "machine") not in ("", "local")
        or field(row, "agent_kind") == "failed"
    ):
        return True
    return field(row, "division") == divisions.OVERSEE_DIVISION or (
        field(row, "mode") == "release"
    )


def _dispatch_from_row(
    row: JsonObject,
    ctx: PriorityContext,
    finished: frozenset[str],
    live_agents: set[str] | None,
) -> PreemptedDispatch | None:
    field = preempt_codec.text_field
    did = field(row, "dispatch_id")
    if _skip_dispatch(row, did, finished):
        return None
    agent = field(row, "agent")
    if live_agents is not None and agent and agent not in live_agents:
        return None
    div, repo = field(row, "division"), field(row, "repo")
    repo_name = Path(repo).name if repo else ""
    rank = priority.LEVELS.get(field(row, "priority"))
    if rank is None:
        rank = priority.rank_for(repo_name, div, ctx.table, ctx.parents)
    if rank <= ctx.cutoff_rank:
        return None
    return PreemptedDispatch(did, div, repo, agent, field(row, "pane"))


def lower_dispatches(
    ctx: PriorityContext,
    exclude_ids: Collection[str],
    *,
    herdr: Runner | None = None,
) -> tuple[PreemptedDispatch, ...]:
    """Active local dispatched workers strictly below ``ctx.cutoff_rank``."""
    folder = divisions.state_path() / "dispatches"
    if not folder.is_dir():
        return ()
    finished = preempt_state.finished_dispatch_ids() | frozenset(exclude_ids)
    live = preempt_state.live_agent_names(herdr)
    targets: list[PreemptedDispatch] = []
    for path in sorted(folder.glob("d-*.json")):
        if (row := preempt_state.read_launch(path)) is None:
            continue
        if (item := _dispatch_from_row(row, ctx, finished, live)) is not None:
            targets.append(item)
    return tuple(targets)
