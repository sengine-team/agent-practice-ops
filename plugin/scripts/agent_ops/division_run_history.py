"""Division run history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


def num_field(raw: object) -> float | None:
    """Return a float for numeric JSON fields while rejecting booleans."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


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


def worktree_history(
    root: Path,
) -> tuple[dict[str, float], dict[str, set[str]], dict[str, float]]:
    """Return latest merge time and merged IDs per division, and each run's end."""
    latest: dict[str, float] = {}
    merged: dict[str, set[str]] = {}
    ended: dict[str, float] = {}
    for row in divisions.read_json_list(root / "dispatch-worktrees.json"):
        did = row.get("dispatch_id")
        stamp = num_field(row.get("ended_at")) or num_field(row.get("created_at"))
        if isinstance(did, str) and stamp is not None:
            ended[did] = stamp
        div_name = row.get("division")
        if not isinstance(div_name, str) or not div_name:
            continue
        if row.get("status") != "merged":
            continue
        if isinstance(did, str):
            merged.setdefault(div_name, set()).add(did)
        if (ts := num_field(row.get("created_at"))) is not None:
            latest[div_name] = max(latest.get(div_name, 0.0), ts)
    return latest, merged, ended
