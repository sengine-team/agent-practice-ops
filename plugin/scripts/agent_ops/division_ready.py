"""Detect open ready work for divisions, including work independent of active dispatches."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    division_ready_active,
    division_ready_plans,
    divisions,
    divisions_match,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

from agent_ops.division_ready_handoffs import READY_GRACE_S as READY_GRACE_S
from agent_ops.division_ready_handoffs import READY_PLAN_WINDOW_S as READY_PLAN_WINDOW_S
from agent_ops.division_ready_handoffs import ReadyScope as ReadyScope
from agent_ops.division_ready_handoffs import ready_handoffs as _ready_handoffs


def _actionable(brief: briefs.Brief, scope: ReadyScope, merged: frozenset[str]) -> bool:
    action = brief.work == "action"
    if brief.severity != "blocker" and not (
        brief.severity == "info" and action and not brief.handoff_id
    ):
        return False
    if brief.id in scope.held or brief.run_id in scope.held:
        return False
    old_enough = scope.moment - brief.created >= scope.grace_s
    if not old_enough or (not action and brief.run_id in merged):
        return False
    return not brief.is_integration_blocker and not brief.has_hold


def _ready_briefs(
    division: str, scope: ReadyScope, merged: frozenset[str]
) -> list[str]:
    return [
        f"{'blocker' if brief.severity == 'blocker' else 'brief'} {brief.id}: {brief.title}"
        for brief in briefs.list_briefs(division, state_dir=scope.root)
        if _actionable(brief, scope, merged)
        and (
            scope.activity is None
            or scope.activity.independent(
                division,
                division_ready_active.work_refs(f"{brief.run_id} {brief.summary}"),
            )
        )
    ]


def direct_repos_map(
    loaded: Mapping[str, divisions.Division],
) -> dict[str, tuple[Path, ...]]:
    """Map each configured division to the git repos whose direct owner is that division."""
    root = divisions_match.projects_root()
    entries = root.iterdir() if root.is_dir() else ()
    all_repos = [*(r for d in loaded.values() for r in d.repos), *entries]
    seen = {p.resolve() for p in all_repos if p.is_dir() and (p / ".git").exists()}
    by_div: dict[str, list[Path]] = {}
    for repo in sorted(seen):
        matched = divisions_match.resolve_division(repo, loaded)
        if not matched.standalone and matched.name in loaded:
            by_div.setdefault(matched.name, []).append(repo)
    return {name: tuple(paths) for name, paths in by_div.items()}


def load_activity_index(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    agents: Sequence[JsonObject] = (),
) -> division_ready_active.ActivityIndex:
    """Preload active-work state and direct division repos once per scan pass."""
    return division_ready_active.load_activity_index(
        root, loaded, agents, direct_repos_map(loaded)
    )


def independent_handoffs(
    division: str, scope: ReadyScope, index: division_ready_active.ActivityIndex
) -> tuple[str, ...]:
    """Ready handoffs that name no ID claimed by the division's active work."""
    safe = division.replace("/", "_").strip() or "general"
    return tuple(
        _ready_handoffs(
            safe, scope, index, division, lambda refs: index.independent(division, refs)
        )
    )


def ready_work_items(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: ReadyScope,
) -> tuple[str, ...]:
    """Surface independent work while workers or scoped decisions are pending."""
    index = scope.activity or load_activity_index(scope.root, loaded)
    safe = div.name.replace("/", "_").strip() or "general"
    if div.name in index.blocked_divs:
        return ()
    latest = index.latest_at.get(div.name, 0.0)
    merged = index.merged_ids.get(div.name, frozenset())
    items = list(independent_handoffs(div.name, scope, index)) + _ready_briefs(
        div.name, scope, merged
    )
    window = (scope.grace_s, scope.window_s)
    repos = (
        direct_repos_map(loaded) if index.repos_by_div is None else index.repos_by_div
    )
    owned = repos.get(div.name, ())
    items.extend(
        division_ready_plans.garden_items(
            scope.root / "garden" / "divisions" / f"{safe}.md",
            owned,
            scope.moment - scope.window_s,
        )
    )
    for repo in owned:
        items.extend(
            division_ready_plans.recent_plans(
                repo, scope.moment, window, latest, scope.git
            )
        )
    return tuple(
        item
        for item in items
        if index.independent(div.name, division_ready_active.work_refs(item))
    )
