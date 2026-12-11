"""Recover owner decision handoffs that are blocked or unacknowledged."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.decision_dialog import field
from agent_ops.decision_routes import review_purpose, route
from agent_ops.decision_scan import GENERAL

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.decision_scan import Snapshot
    from agent_ops.divisions import Division
    from agent_ops.jsontypes import JsonObject

_ACK_WAIT = 900


def _recovery_target(
    owner: str, config: Mapping[str, Division], scan: Snapshot, *, blocked: bool
) -> str:
    if blocked and scan.desk and scan.desk.get("agent_status") != "blocked":
        return GENERAL
    seen = {owner}
    current = config.get(owner)
    while current is not None and current.parent:
        parent = current.parent
        if parent in seen:
            break
        if parent in config and parent not in scan.blocked_leads:
            return parent
        seen.add(parent)
        current = config.get(parent)
    return GENERAL


def _overdue(delivered: object, now: float) -> bool:
    return isinstance(delivered, (int, float)) and now - delivered >= _ACK_WAIT


def recover(
    row: JsonObject,
    scan: Snapshot,
    config: Mapping[str, Division],
    now: float,
) -> None:
    owner = field(row, "division")
    reviewing = row.get("kind") == "question" and row.get("answer") is None
    purpose = review_purpose(row) if reviewing else "route"
    receipt = field(row, f"{purpose}_receipt")
    delivered = row.get("review_delivered" if reviewing else "delivered")
    acknowledged = row.get("review_acknowledged" if reviewing else "acknowledged")
    blocked = owner in scan.blocked_leads and row.get("cleared") is None
    if (
        owner == GENERAL
        or not receipt
        or acknowledged is not None
        or not (blocked or _overdue(delivered, now))
    ):
        return
    if reviewing and row.get("cleared") is not None:
        return
    target = _recovery_target(owner, config, scan, blocked=blocked)
    key = field(row, "id")
    purpose = f"{purpose}-recovery-{target}" if reviewing else f"recovery-{target}"
    if row.get(f"{purpose}_receipt"):
        return
    _ = route(
        row,
        target,
        purpose=purpose,
        note=(
            f"Help {owner} recover",
            f"{owner} is blocked or has yet to acknowledge {receipt}. "
            f"Coordinate recovery with the division and leave its acknowledgement to the owning "
            f"lead. Inspect decision {key} and check current Herdr state before acting. "
            "Have General Staff verify the division evidence and qualify any genuine owner choice.",
        ),
        now=now,
    )


def stale(
    row: JsonObject, scan: Snapshot, config: Mapping[str, Division], now: float
) -> None:
    acknowledged = row.get("acknowledged")
    reappeared = row.get("reappeared")
    if not field(row, "answer") or row.get("cleared") is not None:
        return
    if (
        isinstance(acknowledged, (int, float))
        and isinstance(reappeared, (int, float))
        and reappeared >= acknowledged
    ):
        owner = field(row, "division")
        target = (
            _recovery_target(owner, config, scan, blocked=True)
            if owner in scan.blocked_leads
            else owner
        )
        purpose = "stale" if target == owner else f"stale-{target}"
        if row.get(f"{purpose}_receipt"):
            return
        _ = route(
            row,
            target,
            purpose=purpose,
            note=(
                "Recheck stale owner dialog",
                "The same dialog revision returned after its recorded answer was acknowledged. "
                "Verify its revision and recorded ruling before clearing the stale dialog.",
            ),
            now=now,
        )
