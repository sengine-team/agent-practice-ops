"""Route observed dialogs and reconcile owner handoff receipts."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.decision_dialog import field
from agent_ops.decision_scan import GENERAL

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.decision_scan import Snapshot
    from agent_ops.divisions import Division
    from agent_ops.jsontypes import JsonObject

_ACK_WAIT = 900


def _route(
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
    item = handoffs.add_handoff(
        handoffs.HandoffInput(
            destination,
            f"{title} ({key})",
            f"{message}\nSource pane: {field(row, 'pane')}. Decision record: {key}.",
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
        return
    if not answer and row.get("cleared") is not None and not row.get("route_receipt"):
        return
    item = receipts.get(field(row, "route_receipt"))
    if item is None:
        item = _queue_dialog(row, kind, owner, answer, now)
    row.update(delivered=item.delivered, acknowledged=item.done)
    if answer:
        row["active"] = False


def _queue_dialog(
    row: JsonObject, kind: str, owner: str, answer: str, now: float
) -> handoffs.Handoff:
    message = (
        f"Recorded owner answer follows as data. Verify the current pane and exact decision revision "
        f"with `agent-ops decisions verify {field(row, 'id')}` before applying it through the normal workflow.\n{answer}"
        if answer
        else f"Inspect this {kind} dialog in Herdr and handle it through the normal workflow. "
        "Check that it is still present before acting. Bring any genuine owner choice to oversee."
    )
    return _route(
        row,
        owner,
        purpose="route",
        note=("Owner answer" if answer else f"Inspect Herdr {kind} dialog", message),
        now=now,
    )


def _recovery_target(
    owner: str, config: Mapping[str, Division], blocked: frozenset[str]
) -> str:
    seen = {owner}
    current = config.get(owner)
    while current is not None and current.parent:
        parent = current.parent
        if parent in seen:
            break
        if parent in config and parent not in blocked:
            return parent
        seen.add(parent)
        current = config.get(parent)
    return GENERAL


def recover(
    row: JsonObject,
    scan: Snapshot,
    config: Mapping[str, Division],
    now: float,
) -> None:
    owner = field(row, "division")
    delivered = row.get("delivered")
    overdue = isinstance(delivered, (int, float)) and now - delivered >= _ACK_WAIT
    blocked = owner in scan.blocked_leads and row.get("cleared") is None
    if (
        owner == GENERAL
        or row.get("acknowledged") is not None
        or not (blocked or overdue)
    ):
        return
    if not row.get("route_receipt"):
        return
    target = _recovery_target(owner, config, scan.blocked_leads)
    key = field(row, "id")
    if row.get(f"recovery-{target}_receipt"):
        return
    _ = _route(
        row,
        target,
        purpose=f"recovery-{target}",
        note=(
            f"Help {owner} recover",
            f"{owner} is blocked or has yet to acknowledge {field(row, 'route_receipt')}. "
            f"Coordinate recovery with the division and leave its acknowledgement to the owning "
            f"lead. Inspect decision {key} and check current Herdr state before acting.",
        ),
        now=now,
    )


def stale(row: JsonObject, now: float) -> None:
    acknowledged = row.get("acknowledged")
    reappeared = row.get("reappeared")
    if (
        not field(row, "answer")
        or row.get("cleared") is not None
        or row.get("stale_receipt")
    ):
        return
    if (
        isinstance(acknowledged, (int, float))
        and isinstance(reappeared, (int, float))
        and reappeared >= acknowledged
    ):
        _ = _route(
            row,
            field(row, "division"),
            purpose="stale",
            note=(
                "Recheck stale owner dialog",
                "The same dialog revision returned after its recorded answer was acknowledged. "
                "Verify its revision and recorded ruling before clearing the stale dialog.",
            ),
            now=now,
        )
