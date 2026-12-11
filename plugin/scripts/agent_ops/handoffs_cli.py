"""CLI parsers and handlers for ``agent-ops handoff``."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs, handoffs_deliver, handoffs_orders
from agent_ops.declare import parse_short
from agent_ops.handoff_identity import canonical_division, owns_handoff
from agent_ops.handoff_records import DuplicateHandoffError
from agent_ops.runs import log_event

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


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
        "--after", default="", help="wait up to 30m for a handoff to close"
    )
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
    add_cmd.set_defaults(handoff_handler=_cmd_add)

    list_cmd = sub.add_parser("list", help="list queued handoffs")
    _ = list_cmd.add_argument("--division", default="", help="filter to one division")
    _ = list_cmd.add_argument(
        "--status",
        choices=("pending", "queued", "delivered", "done"),
        help="pending includes queued and delivered handoffs",
    )
    _ = list_cmd.add_argument("--all", dest="include_done", action="store_true")
    _ = list_cmd.add_argument("--json", dest="json_out", action="store_true")
    _ = list_cmd.add_argument(
        "--inbox", action="store_true", help="only unacknowledged inbox handoffs"
    )
    list_cmd.set_defaults(handoff_handler=_cmd_list)

    for action, help_text in (
        ("done", "mark a handoff completed"),
        ("ack", "acknowledge inbox receipt without completing the handoff"),
    ):
        finish = sub.add_parser(action, help=help_text)
        _ = finish.add_argument("id", help="exact handoff ID")
        finish.set_defaults(handoff_handler=_cmd_finish)

    del_cmd = sub.add_parser(
        "deliver", help="deliver undelivered handoffs to division leaders"
    )
    _ = del_cmd.add_argument("--division", default="", help="deliver one division only")
    del_cmd.set_defaults(handoff_handler=_cmd_deliver)


def _cmd_add(args: argparse.Namespace, moment: float) -> int:
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _err(denied)
        return 1
    length = str(args.run_length).strip()
    after = str(args.after).strip()
    if after and (args.inbox or handoffs.find_handoff(after) is None):
        _err("--after requires an existing handoff ID and typed delivery.")
        return 1
    if length:
        try:
            _ = parse_short(f"{length} standing order", moment)
        except ValueError as exc:
            _err(f"--run {length!r}: {exc}")
            return 2
    created = handoffs.add_handoff(
        handoffs.HandoffInput(
            division=str(args.division),
            title=str(args.title),
            message=str(args.message),
            repo=str(args.repo),
            run_length=length,
            inbox=bool(args.inbox),
            after_handoff=after,
        ),
        now=moment,
    )
    order = f" (standing order, {length} runs)" if length else ""
    _out(f"Queued {created.id} -> {created.division}: {created.title}{order}")
    return 0


def _cmd_finish(args: argparse.Namespace, moment: float) -> int:
    ack = args.handoff_command == "ack"
    hid = str(args.id)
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
    div = canonical_division(str(args.division)) or None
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


def _cmd_list(args: argparse.Namespace, _moment: float) -> int:
    items = handoffs.list_handoffs(
        canonical_division(str(args.division)),
        status=args.status,
        include_done=bool(args.include_done),
        inbox=bool(args.inbox),
    )
    if args.json_out:
        _out(json.dumps({"handoffs": [h.to_dict() for h in items]}, indent=2))
    else:
        _out(
            "\n".join(
                f"{h.id} [{handoffs_orders.handoff_state(h)}] {h.title} — {h.message}"
                for h in items
            )
            or ("No matching handoffs." if args.status else "No pending handoffs.")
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
    handler: Callable[[argparse.Namespace, float], int] = args.handoff_handler
    try:
        return handler(args, moment)
    except DuplicateHandoffError as exc:
        _err(str(exc))
        return 1
