"""Check whether divisions have active dispatches, runs, or active owner questions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


@dataclass(frozen=True)
class ActivityIndex:
    """Preloaded per-division active-work state shared across one scan pass."""

    active_divs: frozenset[str] = frozenset()
    latest_at: Mapping[str, float] = field(default_factory=dict[str, float])
    merged_ids: Mapping[str, frozenset[str]] = field(
        default_factory=dict[str, frozenset[str]]
    )
    repos_by_div: Mapping[str, tuple[Path, ...]] | None = None


def num_field(raw: object) -> float | None:
    """Return a float for numeric JSON fields while rejecting booleans."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


def _queued_divs(root: Path) -> set[str]:
    try:
        data = loads_object((root / "dispatch-queue.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return set()
    rows = data.get("queue") if isinstance(data, JsonObject) else None
    if not is_list(rows):
        return set()
    return {
        div
        for r in rows
        if isinstance(r, JsonObject)
        and isinstance(div := r.get("division"), str)
        and div
    }


def _owner_question_divs(root: Path) -> set[str]:
    return {
        div
        for r in divisions.read_json_list(root / "decisions.json")
        if r.get("cleared") is None
        and r.get("answer") is None
        and r.get("active") is True
        and isinstance(div := r.get("division"), str)
        and div
    }


def division_runs(
    loaded: Mapping[str, divisions.Division], agents: Sequence[JsonObject]
) -> dict[str, list[str]]:
    """Group observed run workers by the direct owner of their repository."""
    by_div: dict[str, list[str]] = {}
    for run_id, repo in divisions.working_runs(agents).items():
        div = divisions_match.resolve_division(repo, loaded)
        if not div.standalone:
            by_div.setdefault(div.name, []).append(run_id)
    return by_div


def load_activity_index(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    agents: Sequence[JsonObject],
    repos_by_div: Mapping[str, tuple[Path, ...]] | None = None,
) -> ActivityIndex:
    """Combine observed workers, pending launches, owner questions and merged work."""
    active = (
        _queued_divs(root)
        | _owner_question_divs(root)
        | division_runs(loaded, agents).keys()
    )
    latest: dict[str, float] = {}
    merged: dict[str, set[str]] = {}
    for row in divisions.read_json_list(root / "dispatch-worktrees.json"):
        div_name = row.get("division")
        if not isinstance(div_name, str) or not div_name:
            continue
        if row.get("status") != "merged":
            continue
        if isinstance(did := row.get("dispatch_id"), str):
            merged.setdefault(div_name, set()).add(did)
        if (ts := num_field(row.get("created_at"))) is not None:
            latest[div_name] = max(latest.get(div_name, 0.0), ts)
    return ActivityIndex(
        frozenset(active),
        latest,
        {k: frozenset(v) for k, v in merged.items()},
        repos_by_div,
    )
