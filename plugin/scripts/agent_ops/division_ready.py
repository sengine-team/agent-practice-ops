"""Detect open ready work for divisions that have zero active dispatches or runs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    division_ready_active,
    division_ready_plans,
    divisions,
    divisions_match,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

READY_GRACE_S = 300.0
READY_PLAN_WINDOW_S = 24 * 3600.0
_HEARTBEAT_PREFIX = "Dispatched worker ended a turn"
_HEARTBEAT_MSG = "without filing a manual brief"
_READY_BRIEF_RE = re.compile(
    r"\b(?:plan|audit|gaps?|remediation|docs/plans/)\b", re.IGNORECASE
)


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


def _ready_handoffs(safe: str, scope: ReadyScope) -> list[str]:
    out: list[str] = []
    rows = divisions.read_json_list(scope.root / "handoffs" / f"{safe}.json")
    priority = {"high": 0, "low": 2}
    for row in sorted(rows, key=lambda row: priority.get(str(row.get("priority")), 1)):
        hid = str(row.get("id") or "")
        delivered = division_ready_active.num_field(row.get("delivered"))
        standing = bool(str(row.get("run_length") or "").strip())
        if (
            row.get("done") is None
            and delivered is not None
            and not standing
            and hid not in scope.obsolete
            and scope.moment - delivered >= scope.grace_s
        ):
            out.append(f"handoff {hid}: {row.get('title') or hid}")
    return out


def _info_brief_ready(
    row: JsonObject, scope: ReadyScope, latest: float, merged_ids: frozenset[str]
) -> bool:
    created = division_ready_active.num_field(row.get("created"))
    run_id = str(row.get("run_id") or "")
    title, summary = str(row.get("title") or ""), str(row.get("summary") or "")
    if created is None or not run_id or scope.moment - created > scope.window_s:
        return False
    if (
        latest > created
        or title.startswith(_HEARTBEAT_PREFIX)
        or _HEARTBEAT_MSG in summary
    ):
        return False
    return run_id not in merged_ids or bool(
        _READY_BRIEF_RE.search(f"{title} {summary}")
    )


def _ready_briefs(
    safe: str, scope: ReadyScope, latest: float, merged_ids: frozenset[str]
) -> list[str]:
    out: list[str] = []
    for row in divisions.read_json_list(scope.root / "briefs" / f"{safe}.json"):
        created = division_ready_active.num_field(row.get("created"))
        if row.get("resolved") is not None or created is None:
            continue
        if scope.moment - created < scope.grace_s:
            continue
        sev, bid = str(row.get("severity") or ""), str(row.get("id") or "")
        title = str(row.get("title") or "brief")
        if sev == "blocker":
            out.append(f"blocker {bid}: {title}")
        elif sev == "info" and _info_brief_ready(row, scope, latest, merged_ids):
            out.append(f"brief {bid}: {title}")
    return out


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


def ready_work_items(
    div: divisions.Division,
    loaded: Mapping[str, divisions.Division],
    scope: ReadyScope,
) -> tuple[str, ...]:
    """Return open ready work for ``div`` when zero dispatches/runs are active."""
    index = scope.activity or load_activity_index(scope.root, loaded)
    if div.name in index.active_divs:
        return ()
    latest = index.latest_at.get(div.name, 0.0)
    merged = index.merged_ids.get(div.name, frozenset())
    safe = div.name.replace("/", "_").strip() or "general"
    items = _ready_handoffs(safe, scope) + _ready_briefs(safe, scope, latest, merged)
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
