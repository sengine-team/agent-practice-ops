"""Normalize and select dashboard v1 inventory rows."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

type Scalar = str | int | float | bool | None
type Row = Mapping[str, object]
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
FIELDS = {
    "divisions": ("id", "label", "leader_state"),
    "workers": ("id", "label", "division", "run_id", "state"),
    "runs": ("id", "label", "division", "repo", "state"),
    "dispatches": ("id", "label", "division", "repo", "state", "created_at"),
    "queue": ("id", "label", "division", "repo", "queued_at", "priority"),
    "decisions": (
        "id",
        "label",
        "title",
        "tier",
        "source",
        "kind",
        "division",
        "repo",
        "age_seconds",
        "age",
        "created_at",
        "owner_initiated",
        "active",
        "stale",
        "reason",
        "question",
    ),
    "holds": (
        "id",
        "target_id",
        "reason",
        "authority",
        "state",
        "created_at",
        "released_at",
    ),
}
_TIERS = (
    "owner-required",
    "oversee-qualification",
    "division-review",
    "unrouted/stale",
)
_TIMESTAMPS = frozenset({"queued_at", "created_at", "released_at"})


def timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


def _field(name: str, value: object) -> Scalar:
    if (
        name in _TIMESTAMPS
        and isinstance(value, int | float)
        and not isinstance(value, bool)
    ):
        return timestamp(value)
    return value if isinstance(value, str | int | float | bool) else None


def _project(view: str, row: Row) -> dict[str, Scalar]:
    item = {name: _field(name, row.get(name)) for name in FIELDS[view]}
    if view == "decisions":
        item["label"] = item["label"] or item["title"]
    return item


def _matches(row: Row, filters: Mapping[str, str]) -> bool:
    division = filters.get("division")
    scope = row.get("division", row.get("id"))
    if division is not None and scope != division:
        return False
    query = filters.get("q", "").casefold()
    return not query or any(
        query in value.casefold()
        for key in ("label", "id", "target_id")
        if isinstance(value := row.get(key), str)
    )


def project_rows(view: str, items: Sequence[Row]) -> tuple[dict[str, Scalar], ...]:
    clean = [_project(view, item) for item in items]
    ids = [item["id"] for item in clean]
    if not all(isinstance(item, str) and item for item in ids) or len(set(ids)) != len(
        ids
    ):
        raise ValueError("source rows must have unique nonempty IDs")
    if view in {"divisions", "workers", "runs", "dispatches", "holds"}:
        label = "label" if view == "divisions" else "division"
        clean.sort(
            key=lambda row: (str(row.get(label) or "").casefold(), str(row["id"]))
        )
    return tuple(clean)


def list_data(
    view: str, rows: Sequence[Row] | None, filters: Mapping[str, str]
) -> dict[str, object]:
    selected = [row for row in rows or () if _matches(row, filters)]
    result: dict[str, object] = {
        "total": len(selected) if rows is not None else None,
        "items": [dict(row) for row in selected[: int(filters.get("limit", "50"))]],
    }
    if view == "decisions":
        result["tier_counts"] = {
            tier: None
            if rows is None
            else sum(row.get("tier") == tier for row in selected)
            for tier in _TIERS
        }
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
