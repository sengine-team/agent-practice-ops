"""``agent-ops hold {add,list,release,retier}``: the merge hold store's command line."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Protocol

from agent_ops import divisions, merge_holds, owner_direct
from agent_ops.merge_holds import hold_division, is_pause_hold

if TYPE_CHECKING:
    import argparse
    from collections.abc import Collection, Mapping
    from pathlib import Path


# Use the same lock as division_pause.change for the check and write.
_PAUSE_STORE = "paused-divisions.json"
_PAUSE_ONLY = re.compile(
    r"(?:division paused|owner directive b-[\w-]+ pauses the division"
    r"(?: and prohibits new dispatch)? until (?:explicitly )?resumed)\.?",
    re.IGNORECASE,
)


def add_refusal(
    key: str,
    reason: str,
    paused: Collection[str],
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Why a pause hold may not be filed now, or None."""
    del environ
    if not is_pause_hold(key, reason):
        return None
    div = hold_division(key)
    if div in paused:
        return None
    return (
        f"Division {div} is not paused, so a pause hold on {key} is refused. "
        "Treat the division as active and pick up its ready work."
    )


def settle_pause_holds(
    division: str, environ: Mapping[str, str], *, state_dir: Path | None = None
) -> list[str]:
    """Release eligible pause holds and return diagnostics for those still open."""
    lines: list[str] = []
    for hold in merge_holds.load_holds(state_dir):
        if hold.released is not None or hold_division(hold.key) != division:
            continue
        if not is_pause_hold(hold.key, hold.reason):
            continue
        if hold.authority == "owner":
            lines.append(f"pause hold {hold.id} still open: owner release required")
            continue
        if not _PAUSE_ONLY.fullmatch(hold.reason.strip()):
            lines.append(
                f"pause hold {hold.id} still open: reason is not a recognized pause-only directive"
            )
            continue
        done = merge_holds.release_hold(
            hold.id,
            environ,
            f"division {division} resumed",
            state_dir=state_dir,
        )
        if isinstance(done, str):
            lines.append(f"pause hold {hold.id} still open: {done}")
    return lines


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str) -> argparse.ArgumentParser: ...


def register(commands: _SubParsers) -> None:
    """Register ``agent-ops hold``."""
    cmd = commands.add_parser("hold", help="add, list, release, or retier merge holds")
    sub = cmd.add_subparsers(dest="hold_cmd", required=True)
    add = sub.add_parser("add", help="hold a dispatch id, run id, or branch")
    _ = add.add_argument("key", help="dispatch id, run id, or branch name")
    _ = add.add_argument("--reason", required=True, help="such as owner-review")
    _ = add.add_argument(
        "--authority", choices=merge_holds.AUTHORITIES, help="who may release it"
    )
    retier = sub.add_parser("retier", help="correct a hold's mistaken authority")
    _ = retier.add_argument("hold_id", help="hold id such as mh-20261213-2230-a1b2")
    _ = retier.add_argument(
        "--authority", choices=merge_holds.AUTHORITIES, required=True
    )
    _ = retier.add_argument("--reason", required=True, help="why it was wrong")
    listed = sub.add_parser("list", help="show open holds")
    _ = listed.add_argument("--all", action="store_true", dest="show_all")
    _ = listed.add_argument("--json", action="store_true", dest="json_out")
    release = sub.add_parser("release", help="record a release so merging goes on")
    _ = release.add_argument("hold_id", help="hold id such as mh-20261213-2230-a1b2")
    _ = release.add_argument("--note", default="", help="why it is released")
    owner_direct.add_option(release)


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


def _add(args: argparse.Namespace) -> int:
    if args.authority is None:
        _ = sys.stderr.write(
            "agent-ops: hold add needs --authority owner or --authority lead "
            "(who may release the hold).\n"
        )
        return 2
    key, reason = str(args.key), str(args.reason)
    authority = "lead" if args.authority == "lead" else "owner"
    hold = merge_holds.new_hold(key, reason, authority)
    path = divisions.state_path() / _PAUSE_STORE
    with divisions.file_lock(path):
        paused = [str(row.get("division")) for row in divisions.read_json_list(path)]
        refused = add_refusal(key, reason, paused)
        if refused is not None:
            _ = sys.stderr.write(f"agent-ops: {refused}\n")
            return 1
        hold = merge_holds.add_hold(hold)
    print(_line(hold))
    return 0


def cmd_args(args: argparse.Namespace) -> int:
    """Run one ``hold`` subcommand."""
    action = str(getattr(args, "hold_cmd", ""))
    try:
        if action == "list":
            return _list(bool(args.show_all), bool(args.json_out))
        if action == "add":
            return _add(args)
        if action == "retier":
            authority = "lead" if args.authority == "lead" else "owner"
            return _report(
                merge_holds.retier_hold(
                    str(args.hold_id), authority, str(args.reason), os.environ
                )
            )
        direction = owner_direct.direction(
            getattr(args, "owner_said", None),
            os.environ,
            divisions.standing_desk_reason,
        )
        done = merge_holds.release_hold(
            str(args.hold_id), os.environ, str(args.note), direction=direction
        )
        return _report(done)
    except (merge_holds.HoldStoreError, ValueError) as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 1


def _report(done: merge_holds.Hold | str) -> int:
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
    path = merge_holds.store_path(state_dir)
    with divisions.file_lock(path):
        holds = merge_holds.read_store(path)
        found = next((item for item in holds if item.id == hold.id), None)
        if found is None or found.released is not None or found.detail == detail:
            return found if found is not None else hold
        updated = replace(found, detail=detail)
        merge_holds.write_hold(path, holds, updated)
        return updated
