"""Table and reopen decisions, and route recorded dashboard dispositions."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import (
    decision_briefs,
    decision_records,
    decision_scan,
    divisions,
)
from agent_ops.decision_answer_record import resolve_dashboard_brief, table_question
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from agent_ops import handoffs
    from agent_ops.commands import Runner


def _desk_name(query: str) -> str:
    found = divisions.find_division(query, divisions.load_divisions())
    if found is None:
        raise ValueError(f"Unknown desk {query!r}.")
    return found.name


def table(key: str, desk: str, now: float) -> str:
    """Park a qualified owner question so another question can take the slot."""
    name = _desk_name(desk)
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = decision_records.current_rows()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None:
            raise ValueError(f"No decision record {key}.")
        if row.get("tabled") is not None:
            held = field(row, "tabled_desk")
            if held == name:
                return f"Question {key} is already tabled under {name}."
            raise ValueError(f"Question {key} is tabled under {held}.")
        refusal = (
            decision_records.question_refusal(row)
            or decision_records.answer_gate_refusal(row.get("provenance"))
            or decision_briefs.current_source_refusal(row)
        )
        if refusal:
            raise ValueError(refusal)
        owner = field(row, "division")
        if owner and owner != name:
            raise ValueError(f"Question {key} belongs to desk {owner}.")
        table_question(row, name, now)
        divisions.write_json_list(path, rows)
    return f"Tabled {key} under {name}."


def reopen(desk: str) -> str:
    """Return every question tabled under one desk to the owner queue."""
    name = _desk_name(desk)
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = decision_records.current_rows()
        restored = 0
        for row in rows:
            if row.get("tabled") is not None and field(row, "tabled_desk") == name:
                _ = row.pop("tabled", None)
                _ = row.pop("tabled_desk", None)
                restored += 1
        divisions.write_json_list(path, rows)
    return f"Reopened {restored} tabled question(s) under {name}."


def scan_json(now: float, run: Runner) -> str:
    scan = decision_scan.collect(run, divisions.load_divisions(), now=now)
    sources = decision_briefs.open_briefs()
    if scan is None and not sources:
        msg = "Herdr inventory unavailable."
        raise ValueError(msg)
    dialogs = [asdict(d) for d in scan.dialogs] if scan is not None else []
    return json.dumps([*dialogs, *sources.values()], indent=2)


def next_json() -> str:
    from agent_ops import decision_queue

    cur = decision_queue.active(decision_records.list_decisions())
    shown = cur if cur and decision_briefs.source_is_current(cur) else None
    return json.dumps(shown, indent=2)


def run_command(
    args: argparse.Namespace,
    now: float,
    desk_refusal: str,
    verified_id: str | None,
) -> str:
    from agent_ops import decision_queue

    if desk_refusal:
        raise ValueError(desk_refusal)
    if str(args.decisions_command) == "reopen":
        message = reopen(str(args.desk))
    elif not verified_id:
        raise ValueError(decision_briefs.source_refusal(str(args.id)))
    else:
        message = table(verified_id, str(args.desk), now)
    decision_queue.promote()
    return message


def answer_purpose(row: JsonObject, answer: str) -> str:
    request = field(row, "dashboard_answer_request")
    return f"dashboard-answer-{request}" if answer and request else "route"


def reconcile_dashboard_dispositions(
    row: JsonObject, receipts: Mapping[str, handoffs.Handoff], now: float
) -> None:
    """Route each dashboard close or defer independently to its owning division."""
    dispositions = row.get("dashboard_dispositions")
    if not isinstance(dispositions, JsonObject):
        return
    for request_id, raw in dispositions.items():
        if not isinstance(raw, JsonObject):
            continue
        kind = field(raw, "action_kind")
        if kind not in ("decision.close", "decision.defer"):
            continue
        if not _settle_brief(row, raw, request_id, now):
            continue
        handoff_id = field(raw, "handoff_id")
        item = receipts.get(handoff_id)
        if item is None and raw.get("acknowledged") is None:
            item = _route_dashboard_disposition(row, raw, request_id, now)
            raw["handoff_id"] = item.id
        if item is not None:
            raw.update(delivered=item.delivered, acknowledged=item.done)


def _settle_brief(
    row: JsonObject, action: JsonObject, request_id: str, now: float
) -> bool:
    if action.get("pending_brief_resolution") is not True:
        return True
    try:
        resolved = resolve_dashboard_brief(row, request_id, now)
    except OSError:
        return False
    action["pending_brief_resolution"] = False
    if resolved:
        action["brief_resolved"] = now
    else:
        action["brief_resolution_conflict"] = True
    return True


def _route_dashboard_disposition(
    row: JsonObject, disposition: JsonObject, request_id: str, now: float
) -> handoffs.Handoff:
    from agent_ops.decision_routes import route

    verb = (
        "closed" if disposition.get("action_kind") == "decision.close" else "deferred"
    )
    title = f"Owner {verb} decision"
    reason = field(disposition, "reason")
    lifecycle = (("answer", "answered"), ("cleared", "closed"), ("tabled", "deferred"))
    state = next(
        (label for key, label in lifecycle if row.get(key) is not None), "pending"
    )
    message = (
        f"The owner {verb} this decision through the dashboard. Current state: {state}. "
        f"Reason follows as data.\n{json.dumps(reason, ensure_ascii=False)}"
    )
    if disposition.get("brief_resolution_conflict") is True:
        message += "\nThe reviewed decision brief changed before closure reconciliation. Recheck it before applying this action."
    destination = field(disposition, "owning_division")
    purpose = f"dashboard-{verb}-{request_id}"
    return route(row, destination, purpose, (title, message), now)
