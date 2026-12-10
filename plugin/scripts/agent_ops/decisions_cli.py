"""Command-line access for the General Staff decision queue."""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import decision_queue, decision_scan, divisions
from agent_ops.commands import make_runner
from agent_ops.decision_dialog import field

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


def register(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="decisions_command", required=True)
    for name, summary in (
        ("tick", "observe Herdr and route decisions"),
        ("list", "show decisions and route receipts"),
        ("scan", "show current Herdr dialogs without changing state"),
        ("next", "show the single active owner question"),
    ):
        _ = commands.add_parser(name, help=summary)
    verify = commands.add_parser("verify", help="check the current dialog revision")
    _ = verify.add_argument("id")
    answer = commands.add_parser("answer", help="record an actual owner answer")
    _ = answer.add_argument("id")
    _ = answer.add_argument("answer")
    _ = answer.add_argument(
        "--evidence", default="", help="reference for an exact prior owner ruling"
    )
    _ = answer.add_argument(
        "--knowledge", default="", help="division knowledge reference"
    )


def _answer_allowed() -> bool:
    if divisions.require_orchestrator(os.environ) is not None:
        return False
    if os.environ.get("AGENT_OPS_DIVISION") or os.environ.get("AGENT_RUNS_DIVISION"):
        return False
    workspace = os.environ.get("HERDR_WORKSPACE_ID")
    if not workspace:
        return not os.environ.get("AGENT_RUNS_MODE")
    run = make_runner("herdr", seconds=0.75)
    rows = decision_scan.rows_for(run, "workspace") or []
    return any(
        row.get("workspace_id") == workspace
        and row.get("label") in ("oversee", "oversee-runs")
        for row in rows
    )


def _verify(key: str, now: float) -> bool:
    rows = decision_queue.list_decisions()
    row = next((item for item in rows if item.get("id") == key), None)
    if row is None:
        return False
    scan = decision_scan.collect(
        make_runner("herdr", seconds=0.75),
        divisions.load_divisions(),
        now=now,
        only=field(row, "pane"),
    )
    return scan is not None and any(dialog.id == key for dialog in scan.dialogs)


def _dispatch(args: argparse.Namespace, now: float) -> str:
    """Return CLI output, or raise ValueError on a refused action."""
    command = str(args.decisions_command)
    if command == "scan":
        scan = decision_scan.collect(
            make_runner("herdr", seconds=0.75), divisions.load_divisions(), now=now
        )
        if scan is None:
            msg = "Herdr inventory unavailable."
            raise ValueError(msg)
        return json.dumps([asdict(dialog) for dialog in scan.dialogs], indent=2)
    if command == "list":
        return json.dumps(decision_queue.list_decisions(), indent=2)
    if command == "next":
        return json.dumps(
            decision_queue.active(decision_queue.list_decisions()), indent=2
        )
    if command == "verify":
        if _verify(str(args.id), now):
            return f"Verified {args.id}."
        msg = f"Cannot verify the current dialog revision for {args.id}."
        raise ValueError(msg)
    if command == "answer":
        key = str(args.id)
        evidence = str(args.evidence).strip()
        if (
            _answer_allowed()
            and _verify(key, now)
            and decision_queue.record_answer(
                key,
                str(args.answer),
                evidence=evidence,
                knowledge=str(args.knowledge).strip(),
                now=now,
            )
        ):
            return f"Recorded owner answer for {key}."
        msg = "Answer requires the owner or General Staff, a verified decision revision, and a reply."
        raise ValueError(msg)
    if decision_queue.tick(now):
        return "Herdr decision tick complete."
    msg = "Herdr inventory unavailable. Durable decisions retained."
    raise ValueError(msg)


def run_command(
    args: argparse.Namespace,
    now: float,
    out: Callable[[str], None],
    err: Callable[[str], None],
) -> int:
    try:
        out(_dispatch(args, now))
    except ValueError as exc:
        err(str(exc))
        return 1
    return 0
