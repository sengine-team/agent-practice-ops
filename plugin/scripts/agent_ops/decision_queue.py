"""Persist observed dialogs and route decisions through the division handoff queue."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import (
    decision_briefs,
    decision_duplicates,
    decision_lead_grace,
    decision_local,
    decision_recovery,
    decision_review_receipt,
    decision_routes,
    decision_scan,
    divisions,
    handoffs,
)
from agent_ops.commands import make_runner
from agent_ops.decision_answer_record import (
    dashboard_closed_revision,
    recovered_question_keys,
)
from agent_ops.decision_dialog import field
from agent_ops.decision_records import (
    current_rows,
    eligible,
    path_for_decisions,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.decision_dialog import SourceState
    from agent_ops.decision_scan import Snapshot

HERDR_SCAN_TIMEOUT_S = 3.0

_DESK_NOTE = (
    "Run `agent-ops decisions next` and verify the active ID. Follow the oversee "
    "decision workflow and recheck the recorded gate and scope before asking. "
    "Cite exact prior rulings with `--evidence` and keep their original scope. "
    f"{divisions.OWNER_QUESTION_ROUTE}Wait for the owner in this turn after asking. "
    "Record the reply with `agent-ops decisions answer ID ANSWER`, adding "
    "`--knowledge REFERENCE` for reusable rulings. If canceled or interrupted, leave "
    "the ID pending. The tick routes the answer and selects the next question."
)


def inspection_notice_state(item: handoffs.Handoff, now: float) -> SourceState:
    return decision_lead_grace.inspection_notice_state(
        item, now, make_runner("herdr", seconds=HERDR_SCAN_TIMEOUT_S)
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
        if all((row.get("cleared") is None, key := field(row, "semantic_key")))
    }
    visible: set[str] = set()
    for dialog in scan.dialogs:
        row = questions.get(dialog.semantic_key) or known.get(dialog.id)
        if row is None:
            row = JsonObject(**asdict(dialog), seen=now)
            rows.append(row)
        elif dashboard_closed_revision(row, dialog.id):
            visible.add(field(row, "id"))
            continue
        elif row.get("cleared") is not None:
            row.update(cleared=None, reappeared=now)
        if dialog.semantic_key:
            row.update(semantic_key=dialog.semantic_key, revision_id=dialog.id)
        visible.add(field(row, "id"))
    for row in rows:
        pane = field(row, "pane")
        gone = scan.agent_panes is not None and pane not in scan.agent_panes
        if all(
            (
                pane,
                any((pane in scan.observed, gone)),
                field(row, "id") not in visible,
                row.get("cleared") is None,
            )
        ):
            row.update(cleared=now, active=False)


def _notify_active(row: JsonObject, desk: JsonObject) -> None:
    key = f"decision:{field(row, 'id')}:active"
    if row.get("notified") != key and decision_routes.notify_oversee(
        desk, _DESK_NOTE, key
    ):
        row["notified"] = key


def _select(rows: list[JsonObject]) -> JsonObject | None:
    copies = decision_duplicates.duplicates(rows, eligible)
    for row in rows:
        if field(row, "id") in copies or (
            row.get("active") is True and not eligible(row)
        ):
            row["active"] = False
    pending = active(rows) or next(
        (row for row in rows if eligible(row) and field(row, "id") not in copies), None
    )
    if pending is not None:
        pending["active"] = True
    return pending


def promote() -> None:
    """Fill the single owner-question slot from the current eligible rows."""
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = current_rows()
        _ = _select(rows)
        divisions.write_json_list(path, rows)


def _route_rows(
    rows: list[JsonObject],
    scan: Snapshot | None,
    config: Mapping[str, divisions.Division],
    now: float,
) -> None:
    receipts = {item.id: item for item in handoffs.list_handoffs(include_done=True)}
    recovered = recovered_question_keys(rows)
    for row in rows:
        if isinstance(row.get("dashboard_dispositions"), JsonObject):
            decision_routes.reconcile_dashboard_dispositions(row, receipts, now)
            if row.get("tabled") is not None or row.get("cleared") is not None:
                continue
        decision_routes.route_dialog(row, receipts, now)
        decision_lead_grace.close_obsolete_unknown(row, receipts, now)
        decision_local.close_completed(row, now)
        if scan is not None:
            decision_recovery.recover(row, scan, config, now, recovered)
            decision_recovery.stale(row, scan, config, now)


def _save_watermark(path: Path, watermark: JsonObject) -> None:
    """Replace a changed watermark; a bad file raises and keeps its content."""
    if next(iter(divisions.read_json_list_strict(path)), None) != watermark:
        divisions.write_json_list(path, [watermark])


def tick(now: float) -> bool:
    """Collect, reconcile routes, and keep the desk on the same unanswered ID."""
    path, config = path_for_decisions(), divisions.load_divisions()
    review_path = path.with_name("decision-scan-notice.json")
    run = make_runner("herdr", seconds=HERDR_SCAN_TIMEOUT_S)
    with divisions.file_lock(path):
        rows = current_rows()
        stored = next(iter(divisions.read_json_list(review_path)), None)
        if stored is None:
            revs = decision_briefs.review_revisions(
                rows,
                previously_notified=True,
                held=decision_lead_grace.lead_held(rows, now),
            )
            watermark = JsonObject(revisions=JsonObject(revs))
        else:
            watermark = JsonObject(stored)
        scan = decision_scan.collect(run, config, now=now)
        if scan is not None:
            _observe(rows, scan, now)
        decision_briefs.observe(rows, now)
        divisions.write_json_list(path, rows)
        _route_rows(rows, scan, config, now)
        decision_review_receipt.escalate_authority_deferrals(rows, now)
        pending = _select(rows)
        desk = scan.desk if scan else JsonObject(name=divisions.OVERSEE_DIVISION)
        if pending and (scan is not None or pending.get("source") == "brief"):
            _notify_active(pending, desk)
        current = decision_briefs.review_revisions(
            rows, held=decision_lead_grace.lead_held(rows, now)
        )
        state = decision_recovery.sync_review_notices(current, watermark, now)
        decision_routes.notify_reviews(rows, desk, watermark, current, state)
        divisions.write_json_list(path, rows)
        _save_watermark(review_path, watermark)
    return scan is not None
