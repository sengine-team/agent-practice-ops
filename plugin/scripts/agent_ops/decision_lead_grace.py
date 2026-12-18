"""Keep a decision brief with its live division lead before oversee reviews it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs
from agent_ops.decision_dialog import field

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

LEAD_GRACE_S = 1800.0
_ESCALATE = ("escalate: oversee", "escalate: owner")


def _lead_holds(row: JsonObject, now: float) -> bool:
    stamp = row.get("review_notified_at")
    if not isinstance(stamp, int | float) or isinstance(stamp, bool):
        return False
    summary = field(row, "summary").lower()
    if now - stamp >= LEAD_GRACE_S or any(m in summary for m in _ESCALATE):
        return False
    desk = divisions.find_desk(field(row, "division"), divisions.load_divisions())
    return desk is not None and desk.name not in handoffs.paused_divisions()


def lead_held(rows: list[JsonObject], now: float) -> set[str]:
    """Brief IDs a live division lead keeps from oversee during its review grace."""
    return {field(r, "id") for r in rows if _lead_holds(r, now)}
