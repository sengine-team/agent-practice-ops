"""Route observed dialogs and reconcile owner handoff receipts."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from agent_ops import decision_briefs, divisions, handoffs, wake
from agent_ops.decision_dialog import field
from agent_ops.decision_records import gate_disposition
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping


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
    if knowledge := field(row, "division_knowledge"):
        message += f"\nDivision knowledge reference: {knowledge}."
    source = (
        f"Decision brief: {key}. {field(row, 'title')}"
        if row.get("source") == "brief"
        else f"Source pane: {field(row, 'pane')}. Decision record: {key}."
    )
    inp = handoffs.HandoffInput(
        destination, f"{title} ({key})", f"{message}\n{source}", repo=field(row, "repo")
    )
    item = handoffs.add_handoff(inp, now=now, receipt=receipt)
    row[f"{purpose}_receipt"] = item.id
    return item


def route_dialog(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    kind, owner = field(row, "kind"), field(row, "division")
    answer = field(row, "answer")
    if not answer and kind == "question":
        _review_question(row, receipts, now)
        return
    receipt = field(row, "route_receipt")
    item = receipts.get(receipt)
    if item is None and not receipt and (answer or row.get("cleared") is None):
        item = _queue_dialog(row, kind, owner, answer, now)
    if item is not None:
        row.update(delivered=item.delivered, acknowledged=item.done)
    if answer:
        row["active"] = False


_REVIEW_PURPOSES = {
    "authorized-route": "review-authorized-route",
    "division-review": "review-gate",
}


def review_purpose(row: JsonObject) -> str:
    return _REVIEW_PURPOSES.get(gate_disposition(row.get("provenance")), "review")


def notify_oversee(desk: JsonObject, body: str, key: str) -> bool:
    if not (name := field(desk, "name")):
        return False
    opts = wake.WakeOptions(key=key)
    res = wake.wake_agent(name, body, division=divisions.OVERSEE_DIVISION, opts=opts)
    if res.outcome != "queued":
        return False
    _ = wake.mark_oversee_owed(queued=True, wake=True)
    return True


_REVIEW_NOTE = (
    "Run `agent-ops decisions scan` to review open decision briefs. Verify each genuine "
    "owner choice and any claimed gate's cited lead review before qualifying it with "
    "`agent-ops decisions qualify ID`. Use `agent-ops decisions next` for the active question."
)


def notify_reviews(
    rows: list[JsonObject], desk: JsonObject, now: float, watermark: JsonObject
) -> None:
    notices = [
        item
        for item in handoffs.list_handoffs(divisions.OVERSEE_DIVISION, inbox=True)
        if item.id.startswith("h-message-") and item.message == _REVIEW_NOTE
    ]
    for duplicate in notices[:-1]:
        _ = handoffs.mark_done(duplicate.id, now=now)
    current = decision_briefs.review_revisions(rows)
    prior = watermark.get("revisions")
    revisions = prior if isinstance(prior, JsonObject) else JsonObject()
    if any(revisions.get(key) != revision for key, revision in current.items()):
        previous = field(watermark, "key")
        fingerprint = hashlib.sha256(
            json.dumps([previous, current], sort_keys=True).encode()
        ).hexdigest()
        key = f"decisions-scan:{fingerprint}"
        if not notices and not notify_oversee(desk, _REVIEW_NOTE, key):
            return
        watermark["key"] = fingerprint
    # Keep the old markers readable by a previous Agent Ops version.
    for row in rows:
        if field(row, "id") in current:
            row["notified"] = decision_briefs.review_key(row)
    watermark["revisions"] = current


def _wake_brief_review(row: JsonObject) -> None:
    if row.get("provenance") is not None or row.get("review_notified"):
        return
    found = divisions.find_desk(field(row, "division"), divisions.load_divisions())
    if found is None or found.name in handoffs.paused_divisions():
        return
    bid = field(row, "id")
    key, body = f"brief:{bid}", f"Brief {bid} [decision] -: {field(row, 'title')}"
    if not wake.has_notice(found.name, body, key):
        opts = wake.WakeOptions(key=key, pointer=True)
        res = wake.wake_agent(
            divisions.agent_name(found), body, division=found.name, opts=opts
        )
        if res.outcome != "queued":
            return
    row["review_notified"] = True


def _review_question(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    purpose = review_purpose(row)
    if row.get("cleared") is not None or row.get("local_disposition") is not None:
        return
    if row.get("source") == "brief":
        if purpose == "review":
            _wake_brief_review(row)
        return
    receipt = field(row, f"{purpose}_receipt")
    item = receipts.get(receipt)
    if item is None and not receipt:
        item = route(
            row,
            field(row, "division"),
            purpose=purpose,
            note=(
                "Return approval gate to the owning lead"
                if purpose != "review"
                else "Review Herdr question",
                "Check the current source, scope, and latest disposition in `agent-ops decisions list`. "
                "Keep routine work and verified authorized routes with the lead under existing authority "
                "and native permissions. For a local Sprawl disposition, include the repo, "
                "grant scope, and decision ID in the division's info brief. For a claimed approval gate, "
                "cite the owning lead's findings on existing authority and equivalent routes that preserve "
                "the required evidence. If an owner decision remains, send oversee the binding basis, "
                "affected action, consequence, and recommendation for this source.",
            ),
            now=now,
        )
    if item is not None:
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
    note = ("Owner answer" if answer else f"Inspect Herdr {kind} dialog", message)
    return route(row, owner, "route", note, now)
