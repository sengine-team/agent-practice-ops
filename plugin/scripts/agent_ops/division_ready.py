"""Detect open ready work for divisions, including work independent of active dispatches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    division_ready_active,
    division_ready_plans,
    divisions,
    divisions_match,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

READY_GRACE_S = 300.0
READY_PLAN_WINDOW_S = 24 * 3600.0


@dataclass(frozen=True)
class ReadyScope:
    """Time window, grace period, preloaded activity, and git runner for a scan."""

    root: Path
    moment: float
    grace_s: float = READY_GRACE_S
    window_s: float = READY_PLAN_WINDOW_S
    obsolete: frozenset[str] = frozenset()
    git: Runner | None = None
    activity: division_ready_active.ActivityIndex | None = None
    held: frozenset[str] = frozenset()


def _handoff_refs(row: Mapping[str, object]) -> frozenset[str]:
    text = f"{row.get('id') or ''} {row.get('title') or ''} {row.get('message') or ''}"
    return division_ready_active.work_refs(text)


def _ready_handoffs(
    safe: str,
    scope: ReadyScope,
    clear: Callable[[frozenset[str]], bool] = lambda _refs: True,
) -> list[str]:
    out: list[str] = []
    rows = divisions.read_json_list(scope.root / "handoffs" / f"{safe}.json")
    priority = {"high": 0, "low": 2}
    for row in sorted(rows, key=lambda row: priority.get(str(row.get("priority")), 1)):
        hid = str(row.get("id") or "")
        delivered = division_ready_active.num_field(row.get("delivered"))
        standing = bool(str(row.get("run_length") or "").strip())
        if row.get("done") is not None or row.get("inbox") or row.get("runs"):
            continue
        pending = not standing and hid not in scope.held and hid not in scope.obsolete
        aged = delivered is not None and scope.moment - delivered >= scope.grace_s
        if pending and aged and clear(_handoff_refs(row)):
            out.append(f"handoff {hid}: {row.get('title') or hid}")
    return out


def _ready_briefs(
    division: str, scope: ReadyScope, merged: frozenset[str]
) -> list[str]:
    return [
        f"blocker {brief.id}: {brief.title}"
        for brief in briefs.list_briefs(division, state_dir=scope.root)
        if brief.severity == "blocker"
        and not brief.is_integration_blocker
        and not brief.has_hold
        and brief.id not in scope.held
        and brief.run_id not in scope.held | merged
        and scope.moment - brief.created >= scope.grace_s
    ]


def direct_repos_map(
    loaded: Mapping[str, divisions.Division],
) -> dict[str, tuple[Path, ...]]:
    """Map each configured division to the git repos whose direct owner is that division."""
    root = divisions_match.projects_root()
    entries = (
        (*root.iterdir(), root / "pdomain" / "pdomain-ocr-trainer-spa")
        if root.is_dir()
        else ()
    )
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
        _ready_handoffs(safe, scope, lambda refs: index.independent(division, refs))
    )


def ready_work_items(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: ReadyScope,
) -> tuple[str, ...]:
    """Return open ready work for ``div``.

    An active owner question silences everything. While queued launches or run
    workers are active, only handoffs that name none of their IDs are returned.
    """
    index = scope.activity or load_activity_index(scope.root, loaded)
    safe = div.name.replace("/", "_").strip() or "general"
    if div.name in index.blocked_divs:
        return ()
    if div.name in index.active_divs:
        return independent_handoffs(div.name, scope, index)
    latest = index.latest_at.get(div.name, 0.0)
    merged = index.merged_ids.get(div.name, frozenset())
    items = _ready_handoffs(safe, scope) + _ready_briefs(div.name, scope, merged)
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
    return tuple(items)
