"""Preview, apply, and reverse consolidation groups."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    consolidate,
    consolidate_receipts,
    consolidate_store,
    consolidate_undo,
)

if TYPE_CHECKING:
    from pathlib import Path

refile_handoff = consolidate.refile_handoff
refiled_summary = consolidate.refiled_summary


def configure_parser(parser: argparse.ArgumentParser) -> None:
    _ = parser.add_argument("--division", help="division name or short label")
    _ = parser.add_argument("--apply", action="store_true", dest="consolidate_apply")
    sub = parser.add_subparsers(dest="consolidate_command")
    undo = sub.add_parser("undo", help="reverse one receipt")
    _ = undo.add_argument("receipt_id")
    receipts = sub.add_parser("receipts", help="list consolidation receipts")
    _ = receipts.add_argument("--division", default=argparse.SUPPRESS)


@dataclass(frozen=True)
class Options:
    division: str | None
    command: str | None
    apply: bool
    receipt_id: str


def _list_receipts(state: Path, division: str | None) -> None:
    events = consolidate_receipts.receipts(state)
    ids = {row.get("id") for row in events if row.get("division") == division}
    for row in events:
        if division is None or row.get("id") in ids:
            _ = sys.stdout.write(json.dumps(row) + "\n")


def _pass(
    state: Path, decode: consolidate.BriefDecoder, now: float, options: Options
) -> int:
    if not options.division:
        _ = sys.stderr.write("agent-ops consolidate: specify --division\n")
        return 2
    if options.apply:
        ids = consolidate_store.apply(state, options.division, decode, now)
        lines = [f"Applied {len(ids)} group(s)", *ids]
    else:
        groups = consolidate.plan(
            state, decode, now=now, allowed=frozenset((options.division,))
        )
        lines = list(consolidate.report_lines(groups))
    _ = sys.stdout.write("\n".join(lines) + "\n")
    return 0


def run(
    state: Path, decode: consolidate.BriefDecoder, now: float, options: Options
) -> int:
    """Run the requested operation for a resolved division name."""
    try:
        if options.command is None:
            return _pass(state, decode, now, options)
        if options.command == "receipts" and not options.apply:
            _list_receipts(state, options.division)
            return 0
        if options.command == "undo" and not options.apply and options.division is None:
            consolidate_undo.undo(state, options.receipt_id, now)
            _ = sys.stdout.write(f"Undone {options.receipt_id}\n")
            return 0
    except (consolidate.StateError, OSError, UnicodeError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1
    _ = sys.stderr.write("agent-ops consolidate: invalid options for subcommand\n")
    return 2
