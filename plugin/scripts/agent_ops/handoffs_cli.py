"""CLI parsers and handlers for ``agent-ops handoff``."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs, handoffs_deliver, handoffs_orders
from agent_ops.declare import parse_short
from agent_ops.handoff_identity import owns_handoff
from agent_ops.runs import log_event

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
    _ = add_cmd.add_argument(
        "--inbox", action="store_true", help="queue for out-of-band receipt"
    )
    _ = add_cmd.add_argument(
        "--run",
        dest="run_length",
        default="",
        metavar="LENGTH",
        help="standing build order: the leader keeps starting ticked runs of this "
        "length (such as 8h) until the ready list is done",
    )

    list_cmd = sub.add_parser("list", help="list queued handoffs")
    _ = list_cmd.add_argument("--division", default="", help="filter to one division")
    _ = list_cmd.add_argument("--all", dest="include_done", action="store_true")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")
    _ = list_cmd.add_argument(
        "--inbox", action="store_true", help="only unacknowledged inbox handoffs"
    )

    done_cmd = sub.add_parser("done", help="mark a handoff completed")
    _ = done_cmd.add_argument("id", help="handoff id (e.g. h-20261209-1340-a1b2)")

    ack_cmd = sub.add_parser(
        "ack", help="acknowledge inbox receipt without completing the handoff"
    )
    _ = ack_cmd.add_argument("id", help="exact inbox handoff id")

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
    length = str(getattr(args, "run_length", "") or "").strip()
    if length:
        try:
            _ = parse_short(f"{length} standing order", moment)
        except ValueError as exc:
            _err(f"--run {length!r}: {exc}")
            return 2
    created = handoffs.add_handoff(
        handoffs.HandoffInput(
            division=str(getattr(args, "division", "")),
            title=str(getattr(args, "title", "")),
            message=str(getattr(args, "message", "")),
            repo=str(getattr(args, "repo", "")),
            run_length=length,
            inbox=bool(getattr(args, "inbox", False)),
        ),
        now=moment,
    )
    order = f" (standing order, {length} runs)" if length else ""
    _out(f"Queued {created.id} -> {created.division}: {created.title}{order}")
    return 0


def _cmd_finish(args: argparse.Namespace, moment: float, *, ack: bool = False) -> int:
    hid = str(getattr(args, "id", ""))
    item = handoffs.find_handoff(hid)
    if item is None or (ack and not item.inbox):
        _err(f"No handoff {hid}.")
        return 1
    if (item.inbox or hid.startswith(("h-q-", "h-b-"))) and not owns_handoff(
        item.division
    ):
        _err("Only the receiving division lead can acknowledge this handoff.")
        return 1
    updated = (
        handoffs.acknowledge(item, now=moment)
        if ack
        else handoffs.mark_done(hid, now=moment)
    )
    if updated is None:
        _err(f"No handoff {hid}.")
        return 1
    _out(
        json.dumps(updated.to_dict())
        if ack
        else f"Completed {updated.id} [{updated.division}]: {updated.title}"
    )
    return 0


def _cmd_deliver(args: argparse.Namespace, moment: float) -> int:
    div = _canonical(str(getattr(args, "division", "") or ""))
    sent, failed = handoffs_deliver.deliver_pending(division=div, now=moment)
    _out(f"Delivered {len(sent)} handoff(s).")
    for item in sent:
        _out(f"  {item.id} -> {item.division}: {item.title}")
    reminded, remind_failed = handoffs_deliver.remind_standing(division=div, now=moment)
    for item in reminded:
        _out(f"  reminded {item.division} of standing order {item.id}: {item.title}")
    for div_name in failed:
        _err(f"failed to deliver pending handoff(s) for division {div_name!r}")
    for div_name in remind_failed:
        _err(f"failed to remind division {div_name!r} of its standing order(s)")
    return 1 if failed or remind_failed else 0


def _cmd_list(args: argparse.Namespace) -> int:
    div = _canonical(str(getattr(args, "division", "") or ""))
    items = handoffs.list_handoffs(
        div, include_done=bool(getattr(args, "include_done", False))
    )
    if getattr(args, "inbox", False):
        items = [item for item in items if item.inbox and item.delivered is None]
    if bool(getattr(args, "json_out", False)):
        _out(json.dumps({"handoffs": [h.to_dict() for h in items]}, indent=2))
        return 0
    if not items:
        _out("No pending handoffs.")
        return 0
    for item in items:
        _out(
            f"{item.id} [{handoffs_orders.handoff_state(item)}] {item.title} — {item.message}"
        )
    return 0


def require_open_order(handoff_id: str) -> None:
    """Raise ValueError unless an empty id or an open handoff is named."""
    hid = handoff_id.strip()
    if not hid:
        return
    item = handoffs.find_handoff(hid)
    if item is None:
        msg = f"No handoff {hid}."
        raise ValueError(msg)
    if item.done is not None:
        msg = f"Handoff {hid} is done; queue a new one to keep building."
        raise ValueError(msg)


def link_standing_order(handoff_id: str, run_id: str) -> int:
    """Link ``run_id`` to the handoff, when one is named; 1 when the link failed."""
    hid = handoff_id.strip()
    if not hid:
        return 0
    if handoffs.link_run(hid, run_id) is None:
        _err(f"Run {run_id} started, but handoff {hid} is gone; it was not linked.")
        return 1
    log_event("handoff-run", run=run_id, handoff=hid)
    _out(
        f"Linked run {run_id} to handoff {hid}. When it ends and ready items remain, "
        f"start the next run with --handoff {hid}; when none remain, run "
        f"`agent-ops handoff done {hid}`."
    )
    return 0


def dispatch_handoff(args: argparse.Namespace, moment: float) -> int:
    """Dispatch an ``agent-ops handoff`` subcommand."""
    sub = str(getattr(args, "handoff_command", "list"))
    handlers = {
        "add": lambda: _cmd_add(args, moment),
        "ack": lambda: _cmd_finish(args, moment, ack=True),
        "done": lambda: _cmd_finish(args, moment),
        "deliver": lambda: _cmd_deliver(args, moment),
        "list": lambda: _cmd_list(args),
    }
    return handlers.get(sub, lambda: _cmd_list(args))()
