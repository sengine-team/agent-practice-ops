"""CLI parsers and handlers for ``agent-ops handoff``."""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING

from agent_ops import divisions, handoff_list_view, handoff_reminders, handoffs, wake
from agent_ops import handoffs_deliver as _deliver
from agent_ops import handoffs_orders as _orders
from agent_ops.declare import parse_short
from agent_ops.handoff_cli_parser import (
    configure_handoff_parser as configure_handoff_parser,
)
from agent_ops.handoff_identity import canonical_division, owns_handoff
from agent_ops.handoff_migration import MigrationError, migrate_oversee
from agent_ops.handoff_records import DuplicateHandoffError
from agent_ops.handoff_store import require_open_order as require_open_order
from agent_ops.runs import log_event

deliver_pending = _deliver.deliver_pending

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


def _out(text: str) -> None:
    _ = sys.stdout.write(f"{text}\n")


def _err(text: str) -> None:
    _ = sys.stderr.write(f"agent-ops: {text}\n")


def _cmd_add(args: argparse.Namespace, moment: float) -> int:
    denied = divisions.require_orchestrator(os.environ, allow_chat=True)
    if denied is not None:
        _err(denied)
        return 1
    length = str(args.run_length).strip()
    after = str(args.after).strip()
    if after and (args.inbox or handoffs.find_handoff(after) is None):
        _err("--after requires an existing handoff ID in the scheduled delivery queue.")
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
            priority=handoffs.resolve_priority(args),
        ),
        now=moment,
        receipt=str(args.receipt).strip(),
    )
    order = f" (standing order, {length} runs)" if length else ""
    prio = handoffs.priority_suffix(created.priority)
    _out(f"Queued {created.id}{prio} -> {created.division}: {created.title}{order}")
    return handoff_reminders.deliver_chat(created, _deliver.deliver_pending, moment)


def _cmd_migrate(args: argparse.Namespace, _moment: float) -> int:
    denied = divisions.require_orchestrator(os.environ)
    if denied is not None:
        _err(denied)
        return 1
    count = migrate_oversee(
        handoffs.handoffs_dir(),
        [str(value) for value in args.ids],
        wake.obsolete_decision_receipts(divisions.state_path()),
    )
    _out(f"Migrated {count} Oversee handoff(s).")
    return 0


def _receivable(hid: str, *, ack: bool) -> handoffs.Handoff | None:
    item = handoffs.find_handoff(hid)
    if item is None:
        _err(f"No handoff {hid}.")
    elif ack and not item.inbox and item.delivered is None:
        _err(f"Handoff {hid} has not been delivered yet; nothing to acknowledge.")
    elif (item.inbox or ack or hid.startswith(("h-q-", "h-b-"))) and not owns_handoff(
        item.division
    ):
        _err("Only the receiving agent can acknowledge this handoff.")
    else:
        return item
    if ack and item is not None:
        log_event("handoff-ack-refused", handoff=hid, queue=item.division)
    return None


def _ack_one(hid: str, moment: float) -> handoffs.Handoff | None:
    item = _receivable(hid, ack=True)
    if item is None:
        return None
    if not _orders.inbox_ready(item, moment):
        _err(f"Handoff {hid} is obsolete or awaiting its dependency.")
        return None
    receipt = _deliver.acknowledge_receipt(item, now=moment)
    if receipt is None:
        _err(f"No handoff {hid}.")
    return receipt


def _cmd_ack(args: argparse.Namespace, moment: float) -> int:
    code, payload, error = handoff_reminders.run_ack(
        args,
        select_fn=lambda div, new: handoff_list_view.batch_inbox_items(
            div, moment, new_only=new
        ),
        ack_item_fn=lambda it: _deliver.acknowledge_receipt(it, now=moment),
        ack_id_fn=lambda hid: _ack_one(hid, moment),
    )
    if error:
        _err(error)
    if payload is not None:
        _out(json.dumps(payload))
    return code


def _cmd_done(args: argparse.Namespace, moment: float) -> int:
    hid = str(args.id)
    if _receivable(hid, ack=False) is None:
        return 1
    updated = handoffs.mark_done(hid, now=moment)
    if updated is None:
        _err(f"No handoff {hid}.")
        return 1
    _ = _deliver.acknowledge_receipt(updated, now=moment)
    _out(f"Completed {updated.id} [{updated.division}]: {updated.title}")
    return 0


def _cmd_deliver(args: argparse.Namespace, moment: float) -> int:
    div = canonical_division(str(args.division)) or None
    sent, failed = _deliver.deliver_pending(division=div, now=moment)
    reminded, remind_failed = _deliver.remind_standing(division=div, now=moment)
    _out(f"Inbox newly queued: {len(sent) + len(reminded)} notice(s).")
    for item in sent:
        prio = handoffs.priority_suffix(item.priority)
        _out(f"  {item.id}{prio} -> {item.division}: {item.title}")
    for item in reminded:
        _out(f"  reminded {item.division} of standing order {item.id}: {item.title}")
    for div_name in failed:
        _err(f"failed to deliver pending handoff(s) for division {div_name!r}")
    for div_name in remind_failed:
        _err(f"failed to remind division {div_name!r} of its standing order(s)")
    return 1 if failed or remind_failed else 0


def _cmd_list(args: argparse.Namespace, moment: float) -> int:
    code, stdout_text, stderr_text = handoff_list_view.format_handoff_list(args, moment)
    if stderr_text:
        _err(stderr_text)
    if stdout_text:
        _out(stdout_text)
    return code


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
        f"Linked run {run_id} to handoff {hid}. Keep picking up ready work. "
        f"Use --handoff {hid} for any further requested batches. "
        f"When the work is complete, run `agent-ops handoff done {hid}`."
    )
    return 0


def run(args: argparse.Namespace, moment: float) -> int:
    """Dispatch an ``agent-ops handoff`` subcommand."""
    handlers: dict[str, Callable[[argparse.Namespace, float], int]] = {
        "add": _cmd_add,
        "migrate-oversee": _cmd_migrate,
        "done": _cmd_done,
        "ack": _cmd_ack,
        "deliver": _cmd_deliver,
        "list": _cmd_list,
    }
    handler = handlers[str(args.handoff_command)]
    try:
        return handler(args, moment)
    except (DuplicateHandoffError, MigrationError, OSError) as exc:
        _err(str(exc))
        return 1
