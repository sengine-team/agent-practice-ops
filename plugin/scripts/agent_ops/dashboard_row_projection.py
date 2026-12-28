"""Dashboard row projection."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs

from agent_ops.decision_dashboard_render import format_age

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
        "priority",
        "active",
        "stale",
        "reason",
        "question",
        "context",
        "recommendation",
        "state",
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


def text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _mapping(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def decision_notes(row: Row) -> Row:
    raw = row.get("provenance")
    provenance = raw if _mapping(raw) else {}
    parts = (
        row.get("summary"),
        provenance.get("action"),
        provenance.get("consequence"),
    )
    return {
        "question": row.get("question"),
        "context": "\n\n".join(filter(None, map(text, parts))),
        "recommendation": text(provenance.get("recommendation")),
    }


def observed_decision(item: Row, annotations: Row, pending_ids: set[str]) -> Row:
    key = text(item.get("id"))
    return {
        **item,
        "repo": Path(text(item.get("repo"))).name,
        "question": annotations.get("question") or item.get("title"),
        "context": annotations.get("context"),
        "recommendation": annotations.get("recommendation"),
        "state": "pending" if key in pending_ids else "triage",
    }


def deferred_decision(row: Row, annotations: Row, now: float) -> Row:
    value = row.get("created") or row.get("seen")
    created = float(value) if isinstance(value, int | float) else None
    age = max(0, int(now - created)) if created is not None else 0
    title = text(row.get("title")) or text(row.get("id"))
    return {
        **annotations,
        "id": row.get("id"),
        "label": title,
        "title": title,
        "tier": "owner-required",
        "source": text(row.get("source")) or "dialog",
        "kind": text(row.get("kind")) or "question",
        "division": row.get("division"),
        "repo": Path(text(row.get("repo"))).name,
        "age_seconds": age,
        "age": format_age(age),
        "created_at": created,
        "priority": "Owner choice",
        "active": False,
        "stale": False,
        "reason": "deferred",
        "state": "deferred",
        "question": annotations.get("question") or title,
    }
