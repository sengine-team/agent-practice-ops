"""Decision parser."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import (
    decision_authority,
    decision_list_view,
    decision_qualification,
    decision_scan,
    divisions,
    owner_direct,
    sprawl_grant,
)
from agent_ops.commands import TIMED_OUT, make_runner
from agent_ops.decision_list_view import decision_dashboard as dash

if TYPE_CHECKING:
    import argparse


def register(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="decisions_command", required=True)
    for name, summary in (
        ("tick", "observe dialog and brief decisions, and route answers"),
        ("scan", "show current Herdr dialogs and open decision briefs"),
        ("next", "show the single active owner question"),
    ):
        _ = commands.add_parser(name, help=summary)
    report = commands.add_parser(
        "reconcile",
        help="preview unresolved decisions, duplicate questions and superseding evidence",
    )
    _ = report.add_argument("--division")
    _ = report.add_argument("--json", dest="json_out", action="store_true")
    route = commands.add_parser(
        "route-question", help="request a qualified presenter through General Staff"
    )
    _ = route.add_argument("id")
    _ = route.add_argument("revision")
    table = commands.add_parser("table", help="park a qualified owner question by desk")
    _ = table.add_argument("id")
    _ = table.add_argument("--desk", required=True, help="division or desk name")
    owner_direct.add_option(table)
    reopen = commands.add_parser("reopen", help="return tabled questions for a desk")
    _ = reopen.add_argument("--desk", required=True, help="division or desk name")
    owner_direct.add_option(reopen)
    decision_list_view.configure_list_parser(
        commands.add_parser("list", help="show decisions and route receipts")
    )
    dash.register(commands.add_parser("dashboard", help="show waiting decisions"))
    _ = commands.add_parser(
        "verify", help="check the current dialog or brief"
    ).add_argument("id")
    qualify = commands.add_parser(
        "qualify", help="record the verified decision basis and approval gate review"
    )
    decision_qualification.register(qualify)
    owner_direct.add_option(qualify)
    local = commands.add_parser("local", help="record a division's local disposition")
    _ = local.add_argument("id")
    _ = local.add_argument("brief", help="owning division's info brief")
    _ = local.add_argument("--scope", required=True, help="Sprawl or carve-out")
    _ = local.add_argument("--class", dest="class_id", default="", metavar="ID")
    owner_direct.add_option(local)
    decision_authority.register(
        commands.add_parser("close", help="close a decision or blocker brief"),
        commands.add_parser("authority", help="show who may approve a class"),
    )
    withdrawal = commands.add_parser(
        "withdraw", help="retire a superseded decision without approval"
    )
    _ = withdrawal.add_argument("id")
    _ = withdrawal.add_argument("--superseded-by", required=True, metavar="INFO_BRIEF")
    mode = withdrawal.add_mutually_exclusive_group(required=True)
    _ = mode.add_argument("--preview", action="store_true")
    _ = mode.add_argument("--expected", metavar="PREVIEW_REVISION")
    owner_direct.add_option(withdrawal)
    sprawl_grant.register(commands)
    ans = commands.add_parser("answer", help="record an actual owner answer")
    for name in ("id", "answer"):
        _ = ans.add_argument(name)
    _ = ans.add_argument("--evidence", default="", help="exact prior owner ruling")
    _ = ans.add_argument("--knowledge", default="", help="division knowledge ref")
    owner_direct.add_option(ans)


def desk_refusal() -> str:
    reason = _desk_reason()
    return (
        reason + owner_direct.hint(os.environ, divisions.standing_desk_reason)
        if reason
        else ""
    )


def _desk_reason() -> str:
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
