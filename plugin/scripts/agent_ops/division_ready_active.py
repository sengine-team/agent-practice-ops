"""Check whether divisions have active dispatches, runs, or active owner questions."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

_LIVE_RUN_STATUSES = frozenset({"running", "paused", "wrapping-up", "draining"})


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


def _run_division(raw: JsonObject, loaded: Mapping[str, divisions.Division]) -> str:
    repo = raw.get("units_repo")
    path_str = repo if isinstance(repo, str) and repo else ""
    if not path_str and is_list(repos := raw.get("repos")) and repos:
        path_str = repos[0] if isinstance(repos[0], str) else ""
    if not path_str:
        return ""
    resolved = divisions_match.resolve_division(Path(path_str), loaded)
    return "" if resolved.standalone else resolved.name


def _scan_runs(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    active: set[str],
    latest: dict[str, float],
) -> None:
    runs_dir = root / "runs"
    if not runs_dir.is_dir():
        return
    for record in sorted(runs_dir.glob("*/run.json")):
        try:
            raw = loads_object(record.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        if raw is None or not (div_name := _run_division(raw, loaded)):
            continue
        status, dl = str(raw.get("status") or ""), num_field(raw.get("deadline"))
        if status in _LIVE_RUN_STATUSES and (
            status != "running" or dl is None or dl > moment
        ):
            active.add(div_name)
        if (ts := num_field(raw.get("created") or raw.get("started"))) is not None:
            latest[div_name] = max(latest.get(div_name, 0.0), ts)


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


def load_activity_index(
    root: Path,
    loaded: Mapping[str, divisions.Division],
    moment: float,
    repos_by_div: Mapping[str, tuple[Path, ...]] | None = None,
) -> ActivityIndex:
    """Scan runs, dispatch worktrees, dispatch queue, and decisions once."""
    active = _queued_divs(root) | _owner_question_divs(root)
    latest: dict[str, float] = {}
    merged: dict[str, set[str]] = {}
    _scan_runs(root, loaded, moment, active, latest)
    for row in divisions.read_json_list(root / "dispatch-worktrees.json"):
        div_name = row.get("division")
        if not isinstance(div_name, str) or not div_name:
            continue
        status = str(row.get("status") or "active")
        if status == "active":
            active.add(div_name)
        elif status == "merged" and isinstance(did := row.get("dispatch_id"), str):
            merged.setdefault(div_name, set()).add(did)
        if (ts := num_field(row.get("created_at"))) is not None:
            latest[div_name] = max(latest.get(div_name, 0.0), ts)
    return ActivityIndex(
        frozenset(active),
        latest,
        {k: frozenset(v) for k, v in merged.items()},
        repos_by_div,
    )
