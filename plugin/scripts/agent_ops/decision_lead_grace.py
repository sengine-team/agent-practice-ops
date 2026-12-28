"""Keep decision notices with their live division lead while they still apply."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from agent_ops import (
    decision_scan,
    divisions,
    divisions_hierarchy,
    handoffs,
    wake,
)
from agent_ops.decision_dialog import SourceState, field, source_state
from agent_ops.decision_records import list_decisions, path_for_decisions
from agent_ops.decision_review_receipt import notice_row, recorded_state

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject

LEAD_GRACE_S = 1800.0
_REVIEWS = ("review", "review-gate", "review-authorized-route")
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


def already_reviewed(row: JsonObject, now: float) -> bool:
    """Return True when review can skip a new inbox notice for this brief."""
    if row.get("provenance") is not None or row.get("review_notified"):
        return True
    if not divisions_hierarchy.is_self_filed(field(row, "id")):
        return False
    row.update(review_notified=True, review_notified_at=now)
    return True


def _inspection_reappearance(row: JsonObject) -> int | float | None:
    stamp = row.get("reappeared")
    if (
        row.get("kind") == "unknown"
        and not field(row, "answer")
        and isinstance(stamp, int | float)
    ):
        return stamp
    return None


def notice_kind(
    row: JsonObject, purpose: str
) -> Literal["inspection", "review", "owner-answer"] | None:
    if row.get("source") == "brief":
        return None
    if purpose == "route" or purpose.startswith("dashboard-answer-"):
        return "owner-answer" if field(row, "answer") else "inspection"
    # Recovery requests have no recheck receipt, so they always go out.
    return "review" if purpose in _REVIEWS else None


def inspection_notice_state(
    item: handoffs.Handoff, now: float, runner: Runner
) -> SourceState:
    """Recheck a dialog notice against its source just before inbox delivery.

    Only the stored record makes a notice stale. A dialog the pane scan does not
    show may be hidden or unparsed, so that leaves the notice queued.
    """
    if item.decision_notice is None and not item.id.startswith("h-q-"):
        return "current"
    # A route queues its notice before saving the record that names it.
    with divisions.file_lock(path_for_decisions()):
        row = notice_row(list_decisions(), item.id)
    if row is None:
        return (
            "stale" if item.decision_notice in ("inspection", "review") else "current"
        )
    if settled := recorded_state(row, item):
        return settled
    scan = decision_scan.collect(
        runner, divisions.load_divisions(), now=now, only=field(row, "pane")
    )
    # Herdr could not be read: leave the handoff queued for a later pass.
    if scan is None:
        return "unavailable"
    shown = source_state(row, scan.observed, scan.dialogs) == "current"
    return "current" if shown else "unavailable"


def dialog_receipt(row: JsonObject, purpose: str) -> str:
    key = field(row, "id")
    if purpose == "route" and (stamp := _inspection_reappearance(row)) is not None:
        key = f"{key}-reappeared-{stamp}"
    return f"h-{key}-{purpose}"


def needs_new_inspection(row: JsonObject, item: handoffs.Handoff | None) -> bool:
    stamp = _inspection_reappearance(row)
    return (
        stamp is not None
        and row.get("cleared") is None
        and field(row, "route_receipt") != dialog_receipt(row, "route")
        and (item is None or (item.done is not None and item.done <= stamp))
    )


def close_obsolete_unknown(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    """Close queued unknown-dialog handoffs and inbox notices once cleared."""
    if (
        row.get("cleared") is None
        or field(row, "answer")
        or row.get("kind") != "unknown"
    ):
        return
    item = receipts.get(field(row, "route_receipt"))
    if item is None:
        return
    notice = handoffs.find_delivery_notice(item, wake.receipt_id)
    if notice is not None and notice.done is None:
        _ = handoffs.mark_done(notice.id, now=now)
    if item.done is None:
        item = handoffs.mark_done(item.id, now=now) or item
    row.update(delivered=item.delivered, acknowledged=item.done)
