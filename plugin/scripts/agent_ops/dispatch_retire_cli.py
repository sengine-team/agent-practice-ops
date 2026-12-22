"""Dispatch retire cli."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

from agent_ops import dispatch_cleanup_checks as checks
from agent_ops import (
    merge_holds,
)
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    import argparse
    from collections.abc import Iterable


def _retirement_matches(holds: list[merge_holds.Hold]) -> list[merge_holds.Hold]:
    return [
        hold
        for hold in holds
        if hold.reason.startswith("superseded") and hold.authority == "lead"
    ]


def _retirement_ids(
    wanted: set[str], matches: list[merge_holds.Hold], listed: Iterable[str]
) -> set[str]:
    if wanted:
        return wanted
    return {
        hold.key.removeprefix("dispatch/") for hold in matches if hold.released is None
    } | set(listed)


def _retirement_results(
    ids: set[str],
    matches: list[merge_holds.Hold],
    tools: checks.Tools,
    *,
    apply: bool,
) -> tuple[dict[str, object], bool]:
    from agent_ops import dispatch_retirement

    result: dict[str, object] = {}
    failed = False
    for ident in sorted(ids):
        try:
            status = dispatch_retirement.inspect(ident, tools, apply=apply)
        except (OSError, ValueError, checks.Refused, merge_holds.HoldStoreError) as exc:
            status = f"kept: {exc}"
            failed = True
        result[ident] = {
            "status": status,
            "holds": [
                hold.id
                for hold in matches
                if hold.key.removeprefix("dispatch/") == ident
            ],
        }
    return result, failed


def cmd_retire(args: argparse.Namespace) -> int:
    """Count all candidates and apply only to an explicit, activated subset."""
    tools = checks.Tools(make_runner("git"), make_runner("herdr"), checks.proc_cwds)
    try:
        holds = merge_holds.read_store(merge_holds.store_path(), exact=True)
    except (OSError, merge_holds.HoldStoreError) as exc:
        _ = sys.stderr.write(str(exc) + "\n")
        return 1
    table = merge_holds.retirement_table()
    if table.error:
        _ = sys.stderr.write(f"retirement table unreadable: {table.error}\n")
        return 1
    wanted = {str(v) for v in args.ids}
    if args.apply and not wanted:
        _ = sys.stderr.write("Specify the exact dispatch IDs to retire.\n")
        return 1
    matches = _retirement_matches(holds)
    ids = _retirement_ids(wanted, matches, table.pins)
    result, failed = _retirement_results(ids, matches, tools, apply=bool(args.apply))
    count = sum(h.key.removeprefix("dispatch/") in ids for h in matches)
    _ = sys.stdout.write(
        json.dumps(
            {"dispatch_count": len(ids), "hold_count": count, "dispatches": result},
            sort_keys=True,
        )
        + "\n"
    )
    return int(failed and bool(args.apply))
