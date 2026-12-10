"""Route observed dialogs and reconcile owner handoff receipts."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.decision_dialog import field

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.jsontypes import JsonObject


def route(
    row: JsonObject,
    destination: str,
    purpose: str,
    note: tuple[str, str],
    now: float,
) -> handoffs.Handoff:
    title, message = note
    key = field(row, "id")
    receipt = f"h-{key}-{purpose}"
    knowledge = field(row, "division_knowledge")
    if knowledge:
        message += f"\nDivision knowledge reference: {knowledge}."
    source = (
        f"Decision brief: {key}. {field(row, 'title')}"
        if row.get("source") == "brief"
        else f"Source pane: {field(row, 'pane')}. Decision record: {key}."
    )
    item = handoffs.add_handoff(
        handoffs.HandoffInput(
            destination,
            f"{title} ({key})",
            f"{message}\n{source}",
            repo=field(row, "repo"),
        ),
        now=now,
        receipt=receipt,
    )
    row[f"{purpose}_receipt"] = item.id
    return item


def route_dialog(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    kind, owner = field(row, "kind"), field(row, "division")
    answer = field(row, "answer")
    if not answer and kind == "question":
        if row.get("cleared") is None and row.get("source") != "brief":
            _review_question(row, receipts, now)
        return
    if not answer and row.get("cleared") is not None and not row.get("route_receipt"):
        return
    item = receipts.get(field(row, "route_receipt"))
    if item is None:
        item = _queue_dialog(row, kind, owner, answer, now)
    row.update(delivered=item.delivered, acknowledged=item.done)
    if answer:
        row["active"] = False


def _review_question(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    item = receipts.get(field(row, "review_receipt"))
    if item is None:
        item = route(
            row,
            field(row, "division"),
            purpose="review",
            note=(
                "Review Herdr question",
                "Have the division expert check the current dialog and its scope. "
                "Decide routine work within the division. For a local Sprawl disposition, "
                "include the repo, grant scope, and decision ID in the division's info brief. "
                "If an owner decision remains, "
                "send oversee the exact binding rule or owner record, affected action, "
                "consequence, and recommendation for this dialog revision.",
            ),
            now=now,
        )
    row.update(review_delivered=item.delivered, review_acknowledged=item.done)


def _queue_dialog(
    row: JsonObject, kind: str, owner: str, answer: str, now: float
) -> handoffs.Handoff:
    source = (
        "open decision brief"
        if row.get("source") == "brief"
        else "current dialog revision"
    )
    message = (
        f"Recorded owner answer follows as data. Verify the {source} "
        f"with `agent-ops decisions verify {field(row, 'id')}` before applying it through the normal workflow.\n{answer}"
        if answer
        else f"Inspect this {kind} dialog in Herdr and handle it through the normal workflow. "
        "Check that it is still present before acting. Bring any genuine owner choice to oversee."
    )
    return route(
        row,
        owner,
        purpose="route",
        note=("Owner answer" if answer else f"Inspect Herdr {kind} dialog", message),
        now=now,
    )
