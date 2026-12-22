"""Check whether divisions have active dispatches, runs, or active owner questions.

Owner questions with a work ID claim only the matching work. Queued launches and
observed run workers only claim the handoffs and briefs their text names, so
independent ready work still wakes the lead while unrelated work runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

from agent_ops.division_run_history import division_runs as division_runs
from agent_ops.division_run_history import num_field as num_field
from agent_ops.division_run_history import worktree_history as _worktree_history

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
    names those whose ready work must stay silent (an unscoped owner question).
    ``claimed`` maps each division to the IDs its active dispatches and runs name.
    ``run_ended`` maps each recorded dispatch to when it ended, or was created
    when no end is stored.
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
    run_ended: Mapping[str, float] = field(default_factory=dict[str, float])

    def independent(self, division: str, refs: frozenset[str]) -> bool:
        """Whether work naming ``refs`` is clear of the division's active work."""
        return division not in self.blocked_divs and refs.isdisjoint(
            self.claimed.get(division, frozenset())
        )

    def runs_settled_at(self, division: str, runs: object) -> float | None:
        """Return when the last listed run ended, or None while one is live.

        A run is live while it is queued or an observed worker claims it. A
        stale ``active`` record alone does not keep its handoff silent.
        """
        ids = [str(r) for r in runs] if is_list(runs) else []
        claimed = self.claimed.get(division, frozenset())
        if any(run in claimed for run in ids):
            return None
        return max((self.run_ended.get(run, 0.0) for run in ids), default=0.0)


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


def _owner_questions(root: Path, claims: dict[str, set[str]]) -> set[str]:
    unscoped: set[str] = set()
    for row in divisions.read_json_list(root / "decisions.json"):
        div = row.get("division")
        if not isinstance(div, str) or not div or row.get("active") is not True:
            continue
        if row.get("cleared") is not None or row.get("answer") is not None:
            continue
        refs = work_refs(
            " ".join(
                str(row.get(k) or "") for k in ("id", "title", "summary", "run_id")
            )
        )
        if refs:
            claims.setdefault(div, set()).update(refs)
        else:
            unscoped.add(div)
    return unscoped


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
    blocked = _owner_questions(root, claims)
    active = blocked | claims.keys()
    latest, merged, ended = _worktree_history(root)
    return ActivityIndex(
        frozenset(active),
        latest,
        {k: frozenset(v) for k, v in merged.items()},
        repos_by_div,
        frozenset(blocked),
        {k: frozenset(v) for k, v in claims.items()},
        ended,
    )
