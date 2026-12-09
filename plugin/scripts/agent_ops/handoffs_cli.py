"""CLI parsers and handlers for ``agent-ops handoff``."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs, handoffs_deliver

if TYPE_CHECKING:
    import argparse


def _out(text: str) -> None:
    _ = sys.stdout.write(f"{text}\n")


def _err(text: str) -> None:
    _ = sys.stderr.write(f"agent-ops: {text}\n")


def configure_handoff_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops handoff`` subcommands."""
    sub = cmd.add_subparsers(dest="handoff_command", required=True)
    add_cmd = sub.add_parser("add", help="queue a deterministic handoff to a division")
    _ = add_cmd.add_argument("division", help="target division name or short acronym")
    _ = add_cmd.add_argument("title", help="short handoff title")
    _ = add_cmd.add_argument("message", help="concise handoff instructions")
    _ = add_cmd.add_argument("--repo", default="", help="optional target repo")

    list_cmd = sub.add_parser("list", help="list queued handoffs")
    _ = list_cmd.add_argument("--division", default="", help="filter to one division")
    _ = list_cmd.add_argument("--all", dest="include_done", action="store_true")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")

    done_cmd = sub.add_parser("done", help="mark a handoff completed")
    _ = done_cmd.add_argument("id", help="handoff id (e.g. h-20261209-1340-a1b2)")

    del_cmd = sub.add_parser(
        "deliver", help="deliver undelivered handoffs to division leaders"
    )
    _ = del_cmd.add_argument("--division", default="", help="deliver one division only")


def _canonical(query: str) -> str | None:
    if not query.strip():
        return None
    matched = divisions.find_division(query, divisions.load_divisions())
    return matched.name if matched is not None else query.strip()


def _cmd_add(args: argparse.Namespace, moment: float) -> int:
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _err(denied)
        return 1
    created = handoffs.add_handoff(
        handoffs.HandoffInput(
            division=str(getattr(args, "division", "")),
            title=str(getattr(args, "title", "")),
            message=str(getattr(args, "message", "")),
            repo=str(getattr(args, "repo", "")),
        ),
        now=moment,
    )
    _out(f"Queued {created.id} -> {created.division}: {created.title}")
    return 0


def _cmd_done(args: argparse.Namespace, moment: float) -> int:
    hid = str(getattr(args, "id", ""))
    updated = handoffs.mark_done(hid, now=moment)
    if updated is None:
        _err(f"No handoff {hid}.")
        return 1
    _out(f"Completed {updated.id} [{updated.division}]: {updated.title}")
    return 0


def _cmd_deliver(args: argparse.Namespace, moment: float) -> int:
    div = _canonical(str(getattr(args, "division", "") or ""))
    sent, failed = handoffs_deliver.deliver_pending(division=div, now=moment)
    _out(f"Delivered {len(sent)} handoff(s).")
    for item in sent:
        _out(f"  {item.id} -> {item.division}: {item.title}")
    for div_name in failed:
        _err(f"failed to deliver pending handoff(s) for division {div_name!r}")
    return 1 if failed else 0


def _cmd_list(args: argparse.Namespace) -> int:
    div = _canonical(str(getattr(args, "division", "") or ""))
    items = handoffs.list_handoffs(
        div, include_done=bool(getattr(args, "include_done", False))
    )
    if bool(getattr(args, "json_out", False)):
        _out(json.dumps({"handoffs": [h.to_dict() for h in items]}, indent=2))
        return 0
    if not items:
        _out("No pending handoffs.")
        return 0
    for item in items:
        state = "done" if item.done else ("delivered" if item.delivered else "queued")
        _out(f"{item.id} [{item.division} | {state}] {item.title} — {item.message}")
    return 0


def dispatch_handoff(args: argparse.Namespace, moment: float) -> int:
    """Dispatch ``agent-ops handoff <add|list|done|deliver>``."""
    sub = str(getattr(args, "handoff_command", "list"))
    handlers = {
        "add": lambda: _cmd_add(args, moment),
        "done": lambda: _cmd_done(args, moment),
        "deliver": lambda: _cmd_deliver(args, moment),
        "list": lambda: _cmd_list(args),
    }
    return handlers.get(sub, lambda: _cmd_list(args))()
