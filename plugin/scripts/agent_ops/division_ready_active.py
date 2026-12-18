"""Check whether divisions have active dispatches, runs, or active owner questions.

Owner questions block a division's ready-work wake outright. Queued launches and
observed run workers only claim the handoffs and briefs their text names, so
independent ready work still wakes the lead while unrelated work runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

_WORK_REF = re.compile(
    r"(?<![\w-])(?:[bhdr]-\d{8}-\d{4}-[0-9a-f]{4}|[0-9a-f]{40}|[0-9a-f]{64})(?![\w-])"
)


def work_refs(text: str) -> frozenset[str]:
    """Return the handoff, brief, dispatch, run and full commit IDs ``text`` names."""
    return frozenset(_WORK_REF.findall(text.lower()))


@dataclass(frozen=True)
class ActivityIndex:
    """Preloaded per-division active-work state shared across one scan pass.

    ``active_divs`` names every division with any active work. ``blocked_divs``
    names those whose ready work must stay silent (an active owner question).
    ``claimed`` maps each division to the IDs its active dispatches and runs name.
    """

    active_divs: frozenset[str] = frozenset()
    latest_at: Mapping[str, float] = field(default_factory=dict[str, float])
    merged_ids: Mapping[str, frozenset[str]] = field(
        default_factory=dict[str, frozenset[str]]
    )
    repos_by_div: Mapping[str, tuple[Path, ...]] | None = None
    blocked_divs: frozenset[str] = frozenset()
    claimed: Mapping[str, frozenset[str]] = field(
        default_factory=dict[str, frozenset[str]]
    )

    def independent(self, division: str, refs: frozenset[str]) -> bool:
        """Whether work naming ``refs`` is clear of the division's active work."""
        return division not in self.blocked_divs and refs.isdisjoint(
            self.claimed.get(division, frozenset())
        )


def num_field(raw: object) -> float | None:
    """Return a float for numeric JSON fields while rejecting booleans."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


def _queued_claims(root: Path) -> dict[str, set[str]]:
    try:
        data = loads_object((root / "dispatch-queue.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return {}
    rows = data.get("queue") if isinstance(data, JsonObject) else None
    claims: dict[str, set[str]] = {}
    for r in rows if is_list(rows) else ():
        div = r.get("division") if isinstance(r, JsonObject) else None
        if isinstance(r, JsonObject) and isinstance(div, str) and div:
            text = f"{r.get('id') or ''} {r.get('task') or ''}"
            claims.setdefault(div, set()).update(work_refs(text))
    return claims


def _run_refs(root: Path, run_id: str) -> frozenset[str]:
    try:
        text = (root / "runs" / run_id / "run.json").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        text = ""
    return work_refs(text) | {run_id}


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
    claims = _queued_claims(root)
    for div_name, run_ids in division_runs(loaded, agents).items():
        for run_id in run_ids:
            claims.setdefault(div_name, set()).update(_run_refs(root, run_id))
    blocked = _owner_question_divs(root)
    active = blocked | claims.keys()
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
        frozenset(blocked),
        {k: frozenset(v) for k, v in claims.items()},
    )
