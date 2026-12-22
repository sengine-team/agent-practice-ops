"""Dashboard row projection."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


type Scalar = str | int | float | bool | None

type Row = Mapping[str, object]

FIELDS = {
    "divisions": (
        "id",
        "label",
        "leader_state",
        "open_briefs",
        "linked_briefs",
        "review_briefs",
        "unfinished_handoffs",
        "open_work",
    ),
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
