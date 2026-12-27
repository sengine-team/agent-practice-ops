"""Recover owner decision handoffs that are blocked or unacknowledged."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs
from agent_ops.decision_dialog import field
from agent_ops.decision_records import review_receipt
from agent_ops.decision_routes import REVIEW_NOTE, review_purpose, route
from agent_ops.decision_scan import GENERAL, recovery_target
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.decision_scan import Snapshot
    from agent_ops.divisions import Division


_ACK_WAIT = 900


def recover(
    row: JsonObject,
    scan: Snapshot,
    config: Mapping[str, Division],
    now: float,
    recovered: set[str],
) -> None:
    owner = field(row, "division")
    reviewing = row.get("kind") == "question" and row.get("answer") is None
    stage = review_purpose(row) if reviewing else "route"
    receipt = field(row, f"{stage}_receipt")
    blocked = owner in scan.blocked_leads and row.get("cleared") is None
    if (
        owner == GENERAL
        or not receipt
        or not _recovery_due(row, now, blocked, reviewing)
    ):
        return
    target = recovery_target(owner, config, scan, blocked=blocked)
    purpose = f"{stage}-recovery-{target}" if reviewing else f"recovery-{target}"
    key = field(row, "id")
    semantic = field(row, "semantic_key") or key
    if row.get(f"{purpose}_receipt"):
        return
    if reviewing and target == GENERAL:
        if (field(row, "pane"), owner) in scan.local_questions or semantic in recovered:
            return
        recovered.add(semantic)
    body = (
        f"{owner} is blocked or has yet to acknowledge {receipt}. "
        "Coordinate recovery with the division and leave its acknowledgement to the owning "
        f"lead. Inspect decision {key} and check current Herdr state before acting. "
        "Have General Staff verify the division evidence and qualify any genuine owner choice."
    )
    _ = route(row, target, purpose, (f"Help {owner} recover", body), now)


def _recovery_due(row: JsonObject, now: float, blocked: bool, reviewing: bool) -> bool:
    if reviewing and row.get("cleared") is not None:
        return False
    if row.get("review_acknowledged" if reviewing else "acknowledged") is not None:
        return False
    delivered = row.get("review_delivered" if reviewing else "delivered")
    return blocked or (
        isinstance(delivered, (int, float)) and now - delivered >= _ACK_WAIT
    )


def stale(
    row: JsonObject, scan: Snapshot, config: Mapping[str, Division], now: float
) -> None:
    ack, seen = row.get("acknowledged"), row.get("reappeared")
    if (
        not field(row, "answer")
        or row.get("cleared") is not None
        or not (isinstance(ack, (int, float)) and isinstance(seen, (int, float)))
        or seen < ack
    ):
        return
    owner = field(row, "division")
    target = (
        recovery_target(owner, config, scan, blocked=True)
        if owner in scan.blocked_leads
        else owner
    )
    purpose = "stale" if target == owner else f"stale-{target}"
    if row.get(f"{purpose}_receipt"):
        return
    body = (
        "The same dialog revision returned after its recorded answer was acknowledged. "
        "Verify its revision and recorded ruling before clearing the stale dialog."
    )
    _ = route(row, target, purpose, ("Recheck stale owner dialog", body), now)


def _covers_review(
    notice: handoffs.Handoff, current: dict[str, str], watermark: JsonObject
) -> bool:
    covered = watermark.get("covered")
    if is_list(covered) and is_list(watermark.get("pending")):
        return any(key in current for key in map(str, covered))
    msg = notice.message
    return any(
        (msg == REVIEW_NOTE, "\n- +" in msg, any(f"\n- {k} " in msg for k in current))
    )


def sync_review_notices(
    current: dict[str, str], watermark: JsonObject, now: float
) -> tuple[bool, set[str]]:
    notices = [
        i
        for i in handoffs.list_handoffs(divisions.OVERSEE_DIVISION, inbox=True)
        if all((i.id.startswith("h-message-"), i.message.startswith(REVIEW_NOTE)))
    ]
    raw, covered = watermark.get("pending"), watermark.get("covered")
    pending = set(map(str, raw)) if is_list(raw) else set(current)
    revisions = watermark.get("revisions")
    if isinstance(revisions, JsonObject) and is_list(raw) and is_list(covered):
        for key in (pending - set(map(str, covered))) & current.keys():
            _ = revisions.pop(key, None)
    receipt = review_receipt(watermark, notices) if notices else None
    live = pending & current.keys() if receipt is not None else set[str]()
    keep = receipt is not None and all(
        (live, _covers_review(receipt, current, watermark))
    )
    for stale in notices:
        if not all((keep, stale == receipt)):
            _ = handoffs.mark_done(stale.id, now=now)
    return keep, live
