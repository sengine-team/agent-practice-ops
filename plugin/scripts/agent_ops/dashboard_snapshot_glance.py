"""Overview panels: what is being built now and what waits on the owner."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from agent_ops.decision_dashboard_render import format_age

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.dashboard_snapshot_rows import Scalar

    type Rows = Callable[[str], Sequence[Mapping[str, Scalar]] | None]

LIVE_RUN_STATES = frozenset({"running", "paused", "wrapping-up", "draining"})
NOW_BUILDING_LIMIT = 12
_WORKER_STATES = frozenset({"working", "idle", "blocked"})


def _age_seconds(created_at: Scalar, now: float) -> int | None:
    if not isinstance(created_at, str):
        return None
    try:
        return max(0, int(now - datetime.fromisoformat(created_at).timestamp()))
    except ValueError:
        return None


def _dispatch_state(
    row: Mapping[str, Scalar], workers: Sequence[Mapping[str, Scalar]]
) -> Scalar:
    if row["state"] != "launched":
        return row["state"]
    for worker in workers:
        if row["id"] in {worker.get("run_id"), worker.get("label")}:
            state = worker.get("state")
            if state in _WORKER_STATES:
                return state
    return row["state"]


def _building_row(
    route: str, row: Mapping[str, Scalar], state: Scalar, now: float
) -> dict[str, Scalar]:
    age = _age_seconds(row.get("created_at"), now)
    return {
        "route": route,
        "id": row["id"],
        "label": row.get("label") or row["id"],
        "division": row.get("division") or "",
        "repo": row.get("repo") or "",
        "state": state,
        "age_seconds": age,
        "age": format_age(age) if age is not None else None,
    }


def now_building(rows: Rows, now: float) -> tuple[list[dict[str, Scalar]], int]:
    """Return live runs and active dispatches by division, oldest first, and the total."""
    workers = rows("workers") or ()
    items = [
        _building_row("runs", row, row.get("state"), now)
        for row in rows("runs") or ()
        if row.get("state") in LIVE_RUN_STATES
    ] + [
        _building_row("dispatches", row, _dispatch_state(row, workers), now)
        for row in rows("dispatches") or ()
    ]
    items.sort(
        key=lambda item: (
            str(item["division"]).casefold(),
            -(age if isinstance(age := item["age_seconds"], int) else -1),
            str(item["id"]),
        )
    )
    return items[:NOW_BUILDING_LIMIT], len(items)


def waiting_on_you(rows: Rows, now: float) -> list[dict[str, Scalar]]:
    """Return owner-required decisions and open owner holds, active first, oldest next."""
    items: list[dict[str, Scalar]] = [
        {
            "route": "decisions",
            "id": row["id"],
            "kind": "decision",
            "question": row.get("question") or row.get("title"),
            "division": row.get("division"),
            "repo": row.get("repo"),
            "age_seconds": row.get("age_seconds"),
            "age": row.get("age"),
            "owner_initiated": row.get("owner_initiated") is True,
            "active": row.get("active") is True,
        }
        for row in rows("decisions") or ()
        if row.get("tier") == "owner-required" and row.get("stale") is not True
    ]
    for row in rows("holds") or ():
        if row.get("authority") != "owner" or row.get("state") != "open":
            continue
        age = _age_seconds(row.get("created_at"), now)
        items.append(
            {
                "route": "holds",
                "id": row["id"],
                "kind": "hold",
                "question": f"Owner review: {row.get('reason') or row.get('target_id')}",
                "division": "",
                "repo": "",
                "age_seconds": age,
                "age": format_age(age) if age is not None else None,
                "owner_initiated": False,
                "active": False,
            }
        )
    items.sort(
        key=lambda item: (
            item["active"] is not True,
            -(age if isinstance(age := item["age_seconds"], int) else -1),
        )
    )
    return items
