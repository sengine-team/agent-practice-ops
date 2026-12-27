"""CLI parsers and handlers for ``agent-ops handoff``."""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
from functools import partial
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    guards_evidence,
    handoff_list_view,
    handoff_reminders,
    handoff_rollout,
    handoff_store,
    handoffs,
    inbox_delivery,
    owner_direct,
    wake,
)
from agent_ops import (
    handoff_ready_cli as ready,
)
from agent_ops import handoffs_deliver as _deliver
from agent_ops.guards import guard_ack_id, split_ready
from agent_ops.handoff_add_cli import cmd_add as _cmd_add
from agent_ops.handoff_add_cli import out as _out
from agent_ops.handoff_delivery_args import (
    configure_handoff_parser as configure_handoff_parser,
)
from agent_ops.handoff_delivery_notice import receipt_pending
from agent_ops.handoff_identity import (
    canonical_division,
    may_act,
    owns_handoff,
)
from agent_ops.handoff_migration import MigrationError, migrate_oversee
from agent_ops.handoff_records import DuplicateHandoffError
from agent_ops.handoff_store import require_open_order as require_open_order
from agent_ops.runs import log_event

deliver_pending = _deliver.deliver_pending

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


def _direction(args: argparse.Namespace) -> owner_direct.OwnerDirection | None:
    return owner_direct.direction(
        getattr(args, "owner_said", None), os.environ, divisions.standing_desk_reason
    )


def _cmd_migrate(args: argparse.Namespace, _moment: float) -> int:
    if (denied := divisions.require_orchestrator(os.environ)) is not None:
        return ready.fail(denied)
    obs = wake.obsolete_decision_receipts(divisions.state_path())
    count = migrate_oversee(handoffs.handoffs_dir(), [str(v) for v in args.ids], obs)
    _out(f"Migrated {count} Oversee handoff(s).")
    return 0


def _cmd_reconcile_ready(args: argparse.Namespace, moment: float) -> int:
    division = ready.ready_division(args.division)
    if division is None:
        return ready.fail("A configured division is required", 2)
    apply = bool(args.apply)
    direction = _direction(args)
    if apply and not may_act(division, direction):
        return ready.fail(
            "Only the receiving desk may acknowledge ready-work checks."
            + owner_direct.hint(os.environ, divisions.standing_desk_reason)
        )
    root = handoff_store.handoffs_dir()
    target = handoff_store.division_file(division, inbox=True)
    with ExitStack() as stack:
        if apply:
            _ = stack.enter_context(divisions.file_lock(root / "queues"))
            _ = stack.enter_context(divisions.file_lock(target))
        try:
            rows, checks, eligible = ready.ready_rows(target, division, moment)
        except MigrationError:
            return ready.fail("Cannot reconcile during queue migration")
        if apply and eligible:
            ready.write_ready_rows(rows, eligible, moment)
            divisions.write_json_list(target, rows)
    ids = sorted(eligible)
    applied = ids if apply else []
    owner_direct.record(
        direction, "handoff reconcile-ready", division, changed=bool(applied)
    )
    retained = {k: v for k, v in checks.items() if v}
    report = {
        "division": division,
        "eligible": ids,
        "acknowledged": applied,
        "retained": retained,
    }
    _out(json.dumps(report))
    return 0


def _cmd_session(args: argparse.Namespace, _moment: float) -> int:
    queue = canonical_division(str(args.queue), allow_desk=True)
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    if not session or not queue or "/" in queue or not owns_handoff(queue):
        return ready.fail(
            "Only the receiving Claude session can enroll or disable hook delivery."
        )
    enabled = not args.disable
    binding = inbox_delivery.bind_session(queue, "claude", session, enrolled=enabled)
    report = {"queue": queue, "generation": binding.generation, "enrolled": enabled}
    _out(json.dumps(report))
    return 0


def _cmd_ack(args: argparse.Namespace, moment: float) -> int:
    direction = _direction(args)

    def select(div: str, new_only: bool) -> tuple[str, list[handoffs.Handoff], bool]:
        target, items = handoff_list_view.batch_inbox_items(
            div, moment, new_only=new_only
        )
        kept, skipped = split_ready(items, guards_evidence.evidence_from(args))
        return target, kept, skipped

    code, payload, error = handoff_reminders.run_ack(
        args,
        select_fn=select,
        ack_item_fn=lambda it: _deliver.acknowledge_receipt(it, now=moment),
        ack_id_fn=guard_ack_id(
            lambda h: ready.ack_one(h, moment, direction), args, handoffs.find_handoff
        ),
        direction=direction,
    )
    _ = error and ready.err(error)
    if payload is not None:
        _out(json.dumps(payload))
    return code


def _cmd_rollout(args: argparse.Namespace, _moment: float) -> int:
    hid = str(args.id)
    item = ready.receivable(hid, ack=False)
    if not item or not owns_handoff(item.division):
        return ready.fail("Only the receiving desk can record rollout evidence.")

    def record(current: handoffs.Handoff) -> handoffs.Handoff:
        if args.handoff_command == "require-rollout":
            return handoff_rollout.require(current, args.live_host, args.check)
        return handoff_rollout.record(
            current,
            str(args.host),
            str(args.stage),
            str(args.revision),
            str(args.evidence),
        )

    updated = handoff_store.update_handoff(hid, record)
    if not updated:
        return 1
    _out(f"{hid} {handoff_rollout.summary(updated)}")
    return 0


def _cmd_done(args: argparse.Namespace, moment: float) -> int:
    hid = str(args.id)
    direction = _direction(args)
    item = ready.receivable(hid, ack=False, direction=direction)
    if item is None:
        return 1
    if not handoff_rollout.complete(item):
        return ready.fail(
            f"Live verification pending for {hid}: {handoff_rollout.summary(item)}"
        )
    changes = receipt_pending(item, close=True)
    if (updated := handoffs.mark_done(hid, now=moment)) is None:
        return ready.fail(f"No handoff {hid}.")
    _ = _deliver.acknowledge_receipt(updated, now=moment, close=True)
    owner_direct.record(direction, "handoff done", hid, changed=changes)
    _out(f"Completed {updated.id} [{updated.division}]: {updated.title}")
    return 0


def _cmd_deliver(
    check_notice: _deliver.CheckNotice | None, args: argparse.Namespace, moment: float
) -> int:
    div = canonical_division(str(args.division)) or None
    sent, failed = _deliver.deliver_pending(check_notice, division=div, now=moment)
    reminded, remind_failed = _deliver.remind_standing(division=div, now=moment)
    _out(f"Inbox newly queued: {len(sent) + len(reminded)} notice(s).")
    for item in sent:
        _out(
            f"  {item.id}{handoffs.priority_suffix(item.priority)} -> {item.division}: {item.title}"
        )
    for item in reminded:
        _out(f"  reminded {item.division} of standing order {item.id}: {item.title}")
    for div_name in failed:
        ready.err(f"failed to deliver pending handoff(s) for division {div_name!r}")
    for div_name in remind_failed:
        ready.err(f"failed to remind division {div_name!r} of its standing order(s)")
    return int(bool(failed or remind_failed))


def _cmd_list(args: argparse.Namespace, moment: float) -> int:
    code, stdout_text, stderr_text = handoff_list_view.format_handoff_list(args, moment)
    _ = stderr_text and ready.err(stderr_text)
    _ = stdout_text and _out(stdout_text)
    return code


def link_standing_order(handoff_id: str, run_id: str) -> int:
    """Link ``run_id`` to the handoff, when one is named; 1 when the link failed."""
    hid = handoff_id.strip()
    if not hid:
        return 0
    if handoffs.link_run(hid, run_id) is None:
        return ready.fail(
            f"Run {run_id} started, but handoff {hid} is gone; it was not linked."
        )
    log_event("handoff-run", run=run_id, handoff=hid)
    _out(
        f"Linked run {run_id} to handoff {hid}. Keep picking up ready work. "
        f"Use --handoff {hid} for any further requested batches. "
        f"When the work is complete, run `agent-ops handoff done {hid}`."
    )
    return 0


def run(
    args: argparse.Namespace,
    moment: float,
    refile: handoffs.Refile | None = None,
    check_notice: _deliver.CheckNotice | None = None,
) -> int:
    """Dispatch an ``agent-ops handoff`` subcommand; ``dedupe`` keys ``add``."""
    handlers: dict[str, Callable[[argparse.Namespace, float], int]] = {
        "add": lambda a, m: _cmd_add(a, m, refile, check_notice),
        "migrate-oversee": _cmd_migrate,
        "rollout": _cmd_rollout,
        "require-rollout": _cmd_rollout,
        "done": _cmd_done,
        "ack": _cmd_ack,
        "inbox-session": _cmd_session,
        "reconcile-ready": _cmd_reconcile_ready,
        "deliver": partial(_cmd_deliver, check_notice),
        "list": _cmd_list,
    }
    try:
        return handlers[str(args.handoff_command)](args, moment)
    except (
        inbox_delivery.LedgerError,
        guards_evidence.EvidenceError,
        handoff_rollout.RolloutError,
        DuplicateHandoffError,
        MigrationError,
        OSError,
        ValueError,
    ) as exc:
        return ready.fail(str(exc))
