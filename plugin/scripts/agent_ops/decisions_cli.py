"""Command-line access for the General Staff decision queue."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    decision_authority,
    decision_briefs,
    decision_list_view,
    decision_local,
    decision_qualification,
    decision_queue,
    decision_reconcile,
    decision_records,
    decision_table,
    divisions,
    owner_direct,
    sprawl_grant,
)
from agent_ops.commands import make_runner
from agent_ops.decision_answer_record import Ruling, directable_state
from agent_ops.decision_list_view import decision_dashboard as dash
from agent_ops.decision_queue import (
    inspection_notice_state as inspection_notice_state,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


from agent_ops.decision_parser import desk_refusal as _desk_refusal
from agent_ops.decision_parser import register as register


def _verified_id(key: str, now: float, *, explain: bool) -> str | None:
    if key.startswith("b-"):
        return key if key in decision_briefs.open_briefs() else None
    rows = decision_records.list_decisions()
    run = make_runner("herdr", seconds=0.75)
    return decision_briefs.verified_dialog_id(key, rows, run, now, explain=explain)


def _decision_action(
    command: str,
    args: argparse.Namespace,
    context: tuple[float, decision_authority.EventLog],
    direction: owner_direct.OwnerDirection | None,
) -> str:
    now, log = context
    if command in ("authority", "close"):
        return decision_authority.run(
            command, args, (now, log, lambda: not _desk_refusal())
        )
    key = str(args.id)
    if command == "verify":
        if not _verified_id(key, now, explain=False):
            raise ValueError(f"Cannot verify the current decision source for {key}.")
        return f"Verified {key}."
    desk_refusal = "" if direction else _desk_refusal()
    if command == "local":
        decision_id = None if desk_refusal else _verified_id(key, now, explain=False)
        return decision_authority.local(
            args, decision_id, (now, log), direction=direction
        )
    if desk_refusal:
        raise ValueError(desk_refusal)
    if not (decision_id := _verified_id(key, now, explain=True)):
        raise ValueError(decision_briefs.source_refusal(key))
    if command == "qualify":
        return decision_qualification.qualify_command(args, decision_id, log, direction)
    ev, kn = str(args.evidence).strip(), str(args.knowledge).strip()
    ruling = Ruling(ev, kn, direction)
    if refusal := decision_local.answer_refusal(
        decision_id, str(args.answer), ruling, now=now
    ):
        raise ValueError(refusal)
    return f"Recorded owner answer for {key}."


def _report_command(command: str, args: argparse.Namespace, now: float) -> str | None:
    if command == "scan":
        run = make_runner("herdr", seconds=decision_queue.HERDR_SCAN_TIMEOUT_S)
        return decision_table.scan_json(now, run)
    if command == "reconcile":
        return decision_reconcile.report(args.division, json_out=args.json_out)
    if command == "list":
        rows = decision_records.list_decisions()
        return decision_list_view.render_decisions_list(rows, args)
    if command == "route-question":
        return route_question(str(args.id), str(args.revision), now)
    if command == "next":
        return decision_table.next_json()
    return None


def _dispatch(
    args: argparse.Namespace, now: float, log: decision_authority.EventLog
) -> str:
    """Run one command, recording it when the owner directed it."""
    direction = owner_direct.direction(
        getattr(args, "owner_said", None), os.environ, divisions.standing_desk_reason
    )
    before = directable_state()
    result = _run_action(args, (now, log), direction)
    changed = directable_state() != before
    command = str(args.decisions_command)
    target = str(getattr(args, "id", "") or getattr(args, "desk", ""))
    owner_direct.record(direction, f"decisions {command}", target, changed=changed)
    return result


def _run_action(
    args: argparse.Namespace,
    context: tuple[float, decision_authority.EventLog],
    direction: owner_direct.OwnerDirection | None,
) -> str:
    """Return CLI output, or raise ValueError on a refused action."""
    now, _log = context
    command = str(args.decisions_command)
    result = _report_command(command, args, now)
    if result is not None:
        return result
    if command == "withdraw":
        if not direction and (refusal := _desk_refusal()):
            raise ValueError(refusal)
        return decision_authority.withdraw(args, now, direction)
    if command in ("sprawl-check", "sprawl-grant"):
        return (
            sprawl_grant.check()
            if command == "sprawl-check"
            else sprawl_grant.cmd_args(args)
        )
    if command in (
        "verify",
        "qualify",
        "local",
        "answer",
        "authority",
        "close",
    ):
        return _decision_action(command, args, context, direction)
    if command in ("table", "reopen"):
        return decision_table.run_command(
            args,
            now,
            "" if direction else _desk_refusal(),
            None
            if command == "reopen"
            else _verified_id(str(args.id), now, explain=True),
        )
    if decision_queue.tick(now):
        return "Decision tick complete."
    msg = "Herdr inventory unavailable. Brief decisions reconciled and durable dialogs retained."
    raise ValueError(msg)


def run_command(
    args: argparse.Namespace,
    now: float,
    out: Callable[[str], None],
    err: Callable[[str], None],
    log: decision_authority.EventLog,
) -> int:
    try:
        if str(args.decisions_command) == "dashboard":
            loaders = (decision_records.list_decisions, briefs.list_briefs)
            return dash.run(args, now, out, loaders)
        out(_dispatch(args, now, log))
    except (ValueError, OSError) as exc:
        err(str(exc))
        return 1
    return 0


def route_question(ident: str, revision: str, now: float) -> str:
    """Request delivery without granting presentation or answering the question."""
    from agent_ops import decision_choices, handoffs, wake

    if error := divisions.require_orchestrator(os.environ):
        raise ValueError(error)
    if _verified_id(ident, now, explain=False) != ident:
        raise ValueError("decision source is no longer current")
    with divisions.file_lock(decision_records.path_for_decisions()):
        row = decision_queue.active(decision_records.list_decisions())
        if (
            not row
            or row.get("id") != ident
            or not revision
            or decision_choices.stale(row)
            or revision != (row.get("staff_choice_revision") or row.get("revision_id"))
        ):
            raise ValueError("active owner question or revision changed")
        if refusal := decision_records.presentation_refusal(row, ident, active=True):
            raise ValueError(refusal)
    body = (
        f"Review active owner question {ident} revision {revision}. Verify this exact "
        "revision with agent-ops decisions next before presentation. Use only an already authorized "
        "managed Claude presenter with the hidden decision ID in metadata.source. "
        "If none is available, leave it queued and record the delivery blocker. "
        "This request grants no approval or presentation authority."
    )
    target = divisions.OVERSEE_DIVISION
    receipt = wake.receipt_id(target, body, f"present:{ident}:{revision}")
    sent = handoffs.add_handoff(
        handoffs.HandoffInput(
            target, "Owner question needs a qualified presenter", body, inbox=True
        ),
        now=now,
        receipt=receipt,
    )
    return f"Requested General Staff review {sent.id}. Decision remains pending."
