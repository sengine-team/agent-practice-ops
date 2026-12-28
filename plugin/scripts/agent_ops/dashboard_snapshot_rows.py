"""Normalize and select dashboard v1 inventory rows."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

from agent_ops import dashboard_row_projection
from agent_ops.dashboard_row_projection import FIELDS as FIELDS
from agent_ops.dashboard_row_projection import Scalar as Scalar
from agent_ops.dashboard_row_projection import decision_notes as decision_notes
from agent_ops.dashboard_row_projection import deferred_decision as deferred_decision
from agent_ops.dashboard_row_projection import observed_decision as observed_decision
from agent_ops.dashboard_row_projection import project_rows as project_rows
from agent_ops.dashboard_row_projection import text as text
from agent_ops.dashboard_row_projection import timestamp as timestamp

Row = dashboard_row_projection.Row

type Choice = Mapping[str, str]

SOURCE = {
    "divisions": "herdr",
    "workers": "herdr",
    "runs": "runs",
    "dispatches": "dispatches",
    "queue": "queue",
    "decisions": "decisions",
    "holds": "holds",
    "usage": "usage",
}
_TIERS = (
    "owner-required",
    "oversee-qualification",
    "division-review",
    "unrouted/stale",
)


def _matches(row: Row, division: str | None, query: str) -> bool:
    scope = row.get("division", row.get("id"))
    if division is not None and scope != division:
        return False
    return not query or any(
        query in value.casefold()
        for key in ("label", "id", "target_id", "question", "context", "recommendation")
        if isinstance(value := row.get(key), str)
    )


def _filtered_rows(rows: Sequence[Row], filters: Mapping[str, str]) -> list[Row]:
    division = filters.get("division")
    query = filters.get("q", "").casefold()
    state = filters.get("state")
    return [
        row
        for row in rows
        if _matches(row, division, query)
        and (state is None or row.get("state") == state)
    ]


def _page(
    rows: Sequence[Row], filters: Mapping[str, str], limit: int, counts: dict[str, int]
) -> tuple[int, list[dict[str, object]]]:
    offset = int(filters.get("offset", "0"))
    if offset < 0:
        raise ValueError("offset must be non-negative")
    matched = _filtered_rows(rows, filters)
    for tier in counts:
        counts[tier] = sum(row.get("tier") == tier for row in matched)
    upper = None if limit < 0 else offset + limit
    return len(matched), [dict(row) for row in matched[offset:upper]]


def list_data(
    view: str, rows: Sequence[Row] | None, filters: Mapping[str, str]
) -> dict[str, object]:
    """Count matching rows and decision tiers while retaining only the requested page."""
    limit = int(filters.get("limit", "50"))
    counts: dict[str, int] = dict.fromkeys(_TIERS, 0) if view == "decisions" else {}
    filtered = bool(filters.get("q")) or any(
        key in filters for key in ("division", "state", "offset")
    )
    if not filtered and not counts:
        return {
            "total": len(rows) if rows is not None else None,
            "items": [dict(row) for row in (rows or ())[:limit]],
        }
    total, items = _page(rows or (), filters, limit, counts)
    result: dict[str, object] = {
        "total": total if rows is not None else None,
        "items": items if limit >= 0 else items[:limit],
    }
    if counts:
        result["tier_counts"] = counts if rows is not None else dict.fromkeys(_TIERS)
    return result


def detail(
    rows: Sequence[Row] | None, target: str, choices: Sequence[Choice] | None
) -> dict[str, object] | None:
    if rows is None:
        raise OSError("source has no observation")
    for row in rows:
        if row["id"] == target:
            item = dict(row)
            if choices is not None:
                item["choices"] = [
                    {"id": choice["id"], "label": choice["label"]} for choice in choices
                ]
            content = {
                key: value
                for key, value in item.items()
                if key not in {"age", "age_seconds"}
            }
            revision = hashlib.sha256(
                json.dumps(content, sort_keys=True).encode()
            ).hexdigest()
            return {"item": item, "revision": revision, "allowed_actions": []}
    return None
