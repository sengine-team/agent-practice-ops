"""``agent-ops hold {add,list,release}``: the merge hold store's command line."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Protocol

from agent_ops import divisions, merge_holds

if TYPE_CHECKING:
    import argparse
    from pathlib import Path


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(commands: _SubParsers) -> None:
    """Register ``agent-ops hold``."""
    cmd = commands.add_parser("hold", help="add, list, or release merge holds")
    sub = cmd.add_subparsers(dest="hold_cmd", required=True)
    add = sub.add_parser("add", help="hold a dispatch id, run id, or branch")
    _ = add.add_argument("key", help="dispatch id, run id, or branch name")
    _ = add.add_argument("--reason", required=True, help="such as owner-review")
    _ = add.add_argument(
        "--authority", choices=merge_holds.AUTHORITIES, default="owner"
    )
    listed = sub.add_parser("list", help="show open holds")
    _ = listed.add_argument("--all", action="store_true", dest="show_all")
    _ = listed.add_argument("--json", action="store_true", dest="json_out")
    release = sub.add_parser("release", help="record a release so merging goes on")
    _ = release.add_argument("hold_id", help="hold id such as mh-20261213-2230-a1b2")
    _ = release.add_argument("--note", default="", help="why it is released")


def _line(hold: merge_holds.Hold) -> str:
    state = "open" if hold.released is None else f"released by {hold.released_by}"
    source = f" from {hold.source}" if hold.source != "cli" else ""
    detail = f": {hold.detail}" if hold.detail else ""
    return (
        f"{hold.id}  {hold.key}  {hold.reason}{detail}  "
        f"[{hold.authority} releases; {state}{source}]"
    )


def _list(show_all: bool, json_out: bool) -> int:
    holds = [h for h in merge_holds.load_holds() if show_all or h.released is None]
    if json_out:
        rows = [asdict(hold) for hold in holds]
        for row in rows:
            del row["action_receipts"]
        print(json.dumps(rows, indent=2))
        return 0
    for hold in holds:
        print(_line(hold))
    if not holds:
        print("No open merge holds.")
    return 0


def cmd_args(args: argparse.Namespace) -> int:
    """Run one ``hold`` subcommand."""
    action = str(getattr(args, "hold_cmd", ""))
    try:
        if action == "list":
            return _list(bool(args.show_all), bool(args.json_out))
        if action == "add":
            authority = "lead" if args.authority == "lead" else "owner"
            hold = merge_holds.new_hold(str(args.key), str(args.reason), authority)
            print(_line(merge_holds.add_hold(hold)))
            return 0
        done = merge_holds.release_hold(str(args.hold_id), os.environ, str(args.note))
    except merge_holds.HoldStoreError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1
    if isinstance(done, str):
        _ = sys.stderr.write(f"agent-ops: {done}\n")
        return 1
    print(_line(done))
    return 0


def note_detail(
    hold: merge_holds.Hold, detail: str, *, state_dir: Path | None = None
) -> merge_holds.Hold:
    """Record ``detail`` on an open hold when it changed.

    A released hold is unchanged. The store file is already at its complexity
    ceiling, so this update lives beside the hold command.
    """
    if hold.released is not None or hold.detail == detail:
        return hold
    path = merge_holds.store_path(state_dir)
    with divisions.file_lock(path):
        holds = merge_holds.read_store(path)
        found = next((item for item in holds if item.id == hold.id), None)
        if found is None or found.released is not None or found.detail == detail:
            return found if found is not None else hold
        updated = replace(found, detail=detail)
        divisions.write_json_list(
            path,
            [asdict(updated if item.id == found.id else item) for item in holds],
        )
    return updated
