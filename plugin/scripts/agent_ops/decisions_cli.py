"""Command-line access for the General Staff decision queue."""

from __future__ import annotations

import json
import os
from argparse import SUPPRESS
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    decision_authority,
    decision_briefs,
    decision_list_view,
    decision_local,
    decision_queue,
    decision_records,
    decision_scan,
    divisions,
    sprawl_grant,
)
from agent_ops.commands import TIMED_OUT, make_runner
from agent_ops.decision_list_view import decision_dashboard as dash
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

_QUALIFICATION_MESSAGES = {
    "authorized-route": "Recorded an authorized route for {key}. The tick returns it to the owning lead.",
    "division-review": "Recorded {key} for continued review by the owning lead.",
}


def register(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="decisions_command", required=True)
    for name, summary in (
        ("tick", "observe dialog and brief decisions, and route answers"),
        ("scan", "show current Herdr dialogs and open decision briefs"),
        ("next", "show the single active owner question"),
    ):
        _ = commands.add_parser(name, help=summary)
    list_cmd = commands.add_parser("list", help="show decisions and route receipts")
    decision_list_view.configure_list_parser(list_cmd)
    dash.register(commands.add_parser("dashboard", help="show waiting decisions"))
    verify = commands.add_parser("verify", help="check the current dialog or brief")
    _ = verify.add_argument("id")
    qualify = commands.add_parser(
        "qualify", help="record the verified decision basis and approval gate review"
    )
    _ = qualify.add_argument("id")
    _ = qualify.add_argument(
        "--basis", required=True, choices=decision_records.PROVENANCE_BASES
    )
    for name in decision_records.PROVENANCE_FIELDS:
        _ = qualify.add_argument(f"--{name}", required=True)
    _ = qualify.add_argument(
        "--disposition", choices=decision_records.GATE_DISPOSITIONS, default=SUPPRESS
    )
    _ = qualify.add_argument("--class", dest="class_id", default="", metavar="ID")
    decision_authority.add_evidence_source(qualify)
    for name, help_text in zip(
        decision_records.GATE_REVIEW_FIELDS,
        (
            "citation for the owning lead's review",
            "cited finding on existing authority",
            "cited finding on routes preserving required evidence",
        ),
        strict=True,
    ):
        _ = qualify.add_argument(
            f"--{name.replace('_', '-')}", help=help_text, default=SUPPRESS
        )
    local = commands.add_parser("local", help="record a division's local disposition")
    _ = local.add_argument("id")
    _ = local.add_argument("brief", help="owning division's info brief")
    _ = local.add_argument("--scope", required=True, help="Sprawl or carve-out")
    _ = local.add_argument("--class", dest="class_id", default="", metavar="ID")
    decision_authority.register(
        commands.add_parser("close", help="close a decision or blocker brief"),
        commands.add_parser("authority", help="show who may approve a class"),
    )
    sprawl_grant.register(commands)
    answer = commands.add_parser("answer", help="record an actual owner answer")
    _ = answer.add_argument("id")
    _ = answer.add_argument("answer")
    _ = answer.add_argument(
        "--evidence", default="", help="reference for an exact prior owner ruling"
    )
    _ = answer.add_argument(
        "--knowledge", default="", help="division knowledge reference"
    )


def _desk_refusal() -> str:
    if reason := divisions.require_orchestrator(os.environ):
        return reason
    names = ("AGENT_OPS_DIVISION", "AGENT_RUNS_DIVISION")
    if name := next((name for name in names if os.environ.get(name)), ""):
        return f"General Staff desk required. {name} is set."
    workspace = os.environ.get("HERDR_WORKSPACE_ID")
    if workspace:
        return _workspace_refusal(workspace)
    return (
        "General Staff desk required. AGENT_RUNS_MODE is set without HERDR_WORKSPACE_ID."
        if os.environ.get("AGENT_RUNS_MODE")
        else ""
    )


def _workspace_refusal(workspace: str) -> str:
    run = make_runner("herdr", seconds=0.75)
    result = run(["workspace", "list"])
    if result.returncode == TIMED_OUT:
        return "Herdr workspace lookup timed out (0.75 s limit)."
    rows = decision_scan.rows_from_result(result, "workspace")
    if rows is None:
        return "Herdr workspace lookup failed."
    if any(
        row.get("workspace_id") == workspace
        and row.get("label") in ("oversee", "oversee-runs")
        for row in rows
    ):
        return ""
    return f"Herdr workspace {workspace!r} needs the label 'oversee' or 'oversee-runs'."


def _verified_id(key: str, now: float, *, explain: bool) -> str | None:
    if key.startswith("b-"):
        return key if key in decision_briefs.open_briefs() else None
    return decision_briefs.verified_dialog_id(
        key,
        decision_records.list_decisions(),
        make_runner("herdr", seconds=0.75),
        now,
        explain=explain,
    )


def _qualify(
    args: argparse.Namespace, decision_id: str, log: decision_authority.EventLog
) -> str:
    names = {
        "basis",
        *decision_records.PROVENANCE_FIELDS,
        *decision_records.GATE_REVIEW_FIELDS,
        "disposition",
    }
    provenance = JsonObject(
        (name, str(getattr(args, name)).strip())
        for name in sorted(names.intersection(vars(args)))
    )
    grant = decision_authority.classify(args, provenance)
    if refusal := decision_records.qualify_refusal(decision_id, provenance):
        raise ValueError(refusal)
    return _QUALIFICATION_MESSAGES.get(
        decision_records.gate_disposition(provenance),
        "Qualified {key} for the owner queue.",
    ).format(key=args.id) + decision_authority.qualify_note(
        log, decision_id, grant, provenance
    )


def _decision_action(
    command: str, args: argparse.Namespace, now: float, log: decision_authority.EventLog
) -> str:
    if command in ("authority", "close"):
        return decision_authority.run(
            command, args, (now, log, lambda: not _desk_refusal())
        )
    key = str(args.id)
    if command == "verify":
        if not _verified_id(key, now, explain=False):
            raise ValueError(f"Cannot verify the current decision source for {key}.")
        return f"Verified {key}."
    desk_refusal = _desk_refusal()
    if command == "local":
        decision_id = None if desk_refusal else _verified_id(key, now, explain=False)
        return decision_authority.local(args, decision_id, now, log)
    if desk_refusal:
        raise ValueError(desk_refusal)
    if not (decision_id := _verified_id(key, now, explain=True)):
        raise ValueError(decision_briefs.source_refusal(key))
    if command == "qualify":
        return _qualify(args, decision_id, log)
    if refusal := decision_local.answer_refusal(
        decision_id,
        str(args.answer),
        evidence=str(args.evidence).strip(),
        knowledge=str(args.knowledge).strip(),
        now=now,
    ):
        raise ValueError(refusal)
    return f"Recorded owner answer for {key}."


def _dispatch(
    args: argparse.Namespace, now: float, log: decision_authority.EventLog
) -> str:
    """Return CLI output, or raise ValueError on a refused action."""
    command = str(args.decisions_command)
    if command == "scan":
        scan = decision_scan.collect(
            make_runner("herdr", seconds=0.75), divisions.load_divisions(), now=now
        )
        sources = decision_briefs.open_briefs()
        if scan is None and not sources:
            msg = "Herdr inventory unavailable."
            raise ValueError(msg)
        dialogs = (
            [asdict(dialog) for dialog in scan.dialogs] if scan is not None else []
        )
        return json.dumps([*dialogs, *sources.values()], indent=2)
    if command == "list":
        return decision_list_view.render_decisions_list(
            decision_records.list_decisions(), args
        )
    if command == "next":
        current = decision_queue.active(decision_records.list_decisions())
        return json.dumps(
            current if current and decision_briefs.source_is_current(current) else None,
            indent=2,
        )
    if command == "sprawl-grant":
        return sprawl_grant.cmd_args(args)
    if command in ("verify", "qualify", "local", "answer", "authority", "close"):
        return _decision_action(command, args, now, log)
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
    except ValueError as exc:
        err(str(exc))
        return 1
    return 0
