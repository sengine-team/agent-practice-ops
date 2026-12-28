"""Route observed dialogs and reconcile owner handoff receipts."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from agent_ops import decision_briefs, decision_lead_grace, divisions, handoffs, wake
from agent_ops.decision_dialog import field
from agent_ops.decision_records import gate_disposition
from agent_ops.decision_table import answer_purpose
from agent_ops.decision_table import (
    reconcile_dashboard_dispositions as reconcile_dashboard_dispositions,
)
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
    if knowledge := field(row, "division_knowledge"):
        message += f"\nDivision knowledge reference: {knowledge}."
    source = (
        f"Decision brief: {key}. {field(row, 'title')}"
        if row.get("source") == "brief"
        else f"Source pane: {field(row, 'pane')}. Decision record: {key}."
    )
    inp = handoffs.HandoffInput(
        destination,
        f"{title} ({key})",
        f"{message}\n{source}",
        repo=field(row, "repo"),
        decision_notice=decision_lead_grace.notice_kind(row, purpose),
    )
    receipt = decision_lead_grace.dialog_receipt(row, purpose)
    item = handoffs.add_handoff(inp, now=now, receipt=receipt)
    row[f"{purpose}_receipt"] = item.id
    return item


def route_dialog(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    kind = field(row, "kind")
    answer = field(row, "answer")
    if not answer and kind == "question":
        _review_question(row, receipts, now)
        return
    purpose = answer_purpose(row, answer)
    receipt = field(row, f"{purpose}_receipt")
    item = receipts.get(receipt)
    if (item is None and not receipt and (answer or row.get("cleared") is None)) or (
        decision_lead_grace.needs_new_inspection(row, item)
    ):
        item = _queue_dialog(row, answer, purpose, now)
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


REVIEW_NOTE = (
    "Run `agent-ops decisions scan` to review open decision briefs. Verify each genuine "
    "owner choice and any claimed gate's cited lead review before qualifying it with "
    "`agent-ops decisions qualify ID`. Use `agent-ops decisions next` for the active question."
)
_REVIEW_TITLES = {"review": "Review Herdr question"}


def _review_body(rows: list[JsonObject], changed: set[str]) -> str:
    items = [
        f"- {field(r, 'id')} [{field(r, 'division')}]: {field(r, 'title')}"
        for r in rows
        if field(r, "id") in changed
    ]
    extra = len(items) - 5
    return "\n".join([REVIEW_NOTE, *items[:5], *([f"- +{extra} more"] * (extra > 0))])


def notify_reviews(
    rows: list[JsonObject],
    desk: JsonObject,
    watermark: JsonObject,
    current: dict[str, str],
    notice_state: tuple[bool, set[str]],
) -> None:
    live, still_live = notice_state
    prior = watermark.get("revisions")
    revisions = prior if isinstance(prior, JsonObject) else JsonObject()
    changed = {k for k, rev in current.items() if revisions.get(k) != rev}
    needed = still_live | changed
    if live:
        watermark["pending"] = sorted(needed)
        return
    if needed:
        raw_fp = json.dumps({k: current[k] for k in needed}, sort_keys=True).encode()
        fp = hashlib.sha256(raw_fp).hexdigest()
        body = _review_body(rows, needed)
        if not notify_oversee(desk, body, f"decisions-scan:{fp}"):
            kept = revisions.keys() - still_live
            watermark["revisions"] = JsonObject((k, revisions[k]) for k in kept)
            _ = watermark.pop("pending", None)
            _ = watermark.pop("covered", None)
            return
        watermark.update(key=fp, covered=sorted(needed))
        live = True
    for row in rows:
        if field(row, "id") in current:
            row["notified"] = decision_briefs.review_key(row)
    watermark["revisions"] = JsonObject(current)
    if live:
        watermark["pending"] = sorted(needed)
    else:
        _ = watermark.pop("pending", None)
        _ = watermark.pop("covered", None)


def _wake_brief_review(row: JsonObject, now: float) -> None:
    if decision_lead_grace.already_reviewed(row, now):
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
    row.update(review_notified=True, review_notified_at=now)


_REVIEW_GUIDANCE = (
    "Check the current source, scope, and latest disposition in `agent-ops decisions list`. "
    "Keep routine work and verified authorized routes with the lead under existing authority "
    "and native permissions. For a local Sprawl disposition, include the repo, "
    "grant scope, and decision ID in the division's info brief. For a claimed approval gate, "
    "cite the owning lead's findings on existing authority and equivalent routes that preserve "
    "the required evidence. If an owner decision remains, send oversee the binding basis, "
    "affected action, consequence, and recommendation for this source."
)


def _review_question(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    if row.get("cleared") is not None or row.get("local_disposition") is not None:
        return
    purpose = review_purpose(row)
    if row.get("source") == "brief":
        if purpose == "review":
            _wake_brief_review(row, now)
        return
    receipt = field(row, f"{purpose}_receipt")
    item = receipts.get(receipt)
    if item is None and not receipt:
        title = _REVIEW_TITLES.get(purpose, "Return approval gate to the owning lead")
        item = route(
            row, field(row, "division"), purpose, (title, _REVIEW_GUIDANCE), now
        )
    if item is not None:
        row.update(review_delivered=item.delivered, review_acknowledged=item.done)


def _queue_dialog(
    row: JsonObject,
    answer: str,
    purpose: str,
    now: float,
) -> handoffs.Handoff:
    kind, owner = field(row, "kind"), field(row, "division")
    src = (
        "open decision brief"
        if row.get("source") == "brief"
        else "current dialog revision"
    )
    message = (
        f"Recorded owner answer follows as data. Verify the {src} "
        f"with `agent-ops decisions verify {field(row, 'id')}` before applying it through the normal workflow.\n{json.dumps(answer, ensure_ascii=False)}"
        if answer
        else f"Inspect this {kind} dialog in Herdr and handle it through the normal workflow. "
        "Check that it is still present before acting. Bring any genuine owner choice to oversee."
    )
    title = "Owner answer" if answer else f"Inspect Herdr {kind} dialog"
    item = route(row, owner, purpose, (title, message), now)
    row["route_receipt"] = item.id
    return item
