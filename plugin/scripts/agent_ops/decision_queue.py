"""Persist observed dialogs and route decisions through the division handoff queue."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import (
    decision_briefs,
    decision_recovery,
    decision_routes,
    decision_scan,
    divisions,
    handoffs,
)
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field
from agent_ops.decision_records import (
    eligible,
    list_decisions,
    path_for_decisions,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.decision_scan import Snapshot

HERDR_SCAN_TIMEOUT_S = 3.0

_DESK_NOTE = (
    "Run `agent-ops decisions next` and verify the active ID. Follow the oversee "
    "decision workflow and recheck the recorded gate and scope before asking. "
    "Cite exact prior rulings with `--evidence` and keep their original scope. Ask open "
    "questions with the native question tool and wait for the owner in this turn. "
    "Record the reply with `agent-ops decisions answer ID ANSWER`, adding "
    "`--knowledge REFERENCE` for reusable rulings. If canceled or interrupted, leave "
    "the ID pending. The tick routes the answer and selects the next question."
)
_REVIEW_NOTE = (
    "Run `agent-ops decisions scan` to review open decision briefs. Verify each genuine "
    "owner choice and any claimed gate's cited lead review before qualifying it with "
    "`agent-ops decisions qualify ID`. Use `agent-ops decisions next` for the active question."
)


def active(rows: list[JsonObject]) -> JsonObject | None:
    return next((r for r in rows if r.get("active") is True and eligible(r)), None)


def _observe(rows: list[JsonObject], scan: Snapshot, now: float) -> None:
    known = {field(row, "id"): row for row in rows}
    known.update((field(row, "revision_id"), row) for row in rows)
    # After a dialog clears, matching text alone cannot carry a prior ruling forward.
    questions = {
        key: row
        for row in rows
        if row.get("cleared") is None and (key := field(row, "semantic_key"))
    }
    visible: set[str] = set()
    for dialog in scan.dialogs:
        row = questions.get(dialog.semantic_key) or known.get(dialog.id)
        if row is None:
            row = JsonObject(**asdict(dialog), seen=now)
            rows.append(row)
        elif row.get("cleared") is not None:
            row.update(cleared=None, reappeared=now)
        if dialog.semantic_key:
            row.update(semantic_key=dialog.semantic_key, revision_id=dialog.id)
        visible.add(field(row, "id"))
    for row in rows:
        if (
            field(row, "pane") in scan.observed
            and field(row, "id") not in visible
            and row.get("cleared") is None
        ):
            row.update(cleared=now, active=False)


def _notify_active(row: JsonObject, desk: JsonObject) -> None:
    key = f"decision:{field(row, 'id')}:active"
    if row.get("notified") != key and decision_routes.notify_oversee(
        desk, _DESK_NOTE, key
    ):
        row["notified"] = key


def _notify_reviews(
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
        if not notices and not decision_routes.notify_oversee(desk, _REVIEW_NOTE, key):
            return
        watermark["key"] = fingerprint
    # Keep the old markers readable by a previous Agent Ops version.
    for row in rows:
        if field(row, "id") in current:
            row["notified"] = decision_briefs.review_key(row)
    watermark["revisions"] = current


def _select(rows: list[JsonObject]) -> JsonObject | None:
    for row in rows:
        if row.get("active") is True and not eligible(row):
            row["active"] = False
    pending = active(rows)
    if pending is None:
        pending = next((row for row in rows if eligible(row)), None)
        if pending is not None:
            pending["active"] = True
    return pending


def tick(now: float) -> bool:
    """Collect, reconcile routes, and keep the desk on the same unanswered ID."""
    path = path_for_decisions()
    review_path = path.with_name("decision-scan-notice.json")
    config = divisions.load_divisions()
    run = make_runner("herdr", seconds=HERDR_SCAN_TIMEOUT_S)
    with divisions.file_lock(path):
        rows = list_decisions()
        stored = next(iter(divisions.read_json_list(review_path)), None)
        watermark = (
            JsonObject(
                revisions=JsonObject(
                    **decision_briefs.review_revisions(rows, previously_notified=True)
                )
            )
            if stored is None
            else JsonObject(stored)
        )
        scan = decision_scan.collect(run, config, now=now)
        if scan is not None:
            _observe(rows, scan, now)
        decision_briefs.observe(rows, now)
        divisions.write_json_list(path, rows)
        receipts = {item.id: item for item in handoffs.list_handoffs(include_done=True)}
        for row in rows:
            decision_routes.route_dialog(row, receipts, now)
            decision_briefs.close_completed(row, now)
            if scan is not None:
                decision_recovery.recover(row, scan, config, now)
                decision_recovery.stale(row, scan, config, now)
        pending = _select(rows)
        desk = scan.desk if scan else JsonObject(name=divisions.OVERSEE_DIVISION)
        if pending and (scan is not None or pending.get("source") == "brief"):
            _notify_active(pending, desk)
        _notify_reviews(rows, desk, now, watermark)
        if watermark != stored:
            divisions.write_json_list(review_path, [watermark])
        divisions.write_json_list(path, rows)
    return scan is not None
