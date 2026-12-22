"""Durable receipt bookkeeping and escalation for standing handoff reminders."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, handoffs, owner_direct, wake
from agent_ops.guards import evidence_from, split_ready
from agent_ops.handoff_delivery_notice import acknowledge_each
from agent_ops.handoff_identity import may_act
from agent_ops.runs import log_event

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.handoffs import Handoff

    type DeliverFn = Callable[..., tuple[list[Handoff], list[str]]]
    type AckFn = Callable[[Handoff], Handoff | None]
    type AckIdFn = Callable[[str], Handoff | None]
    type SelectFn = Callable[[str, bool], tuple[str, list[Handoff]]]


def reminder_episode_key(item: Handoff) -> str:
    return f"reminder:{item.id}:{item.runs[-1]}"


def escalate_if_notified(item: Handoff, moment: float) -> bool:
    """File the terminal blocker if the episode has already had its notice."""
    if item.runs and item.reminded is None:
        return False
    escalation = briefs.BriefInput(
        division=item.division,
        title=f"Standing build order stalled: {item.title}",
        summary=(
            f"Handoff {item.id} still has no active run after the grace period "
            f"(latest linked run: {item.runs[-1] if item.runs else 'none'}). Start a run with --handoff {item.id}, or "
            f"close it with `agent-ops handoff done {item.id}`."
        ),
        severity="blocker",
        notify=False,
    )
    filed: briefs.Brief | None = None

    def commit(current: Handoff) -> Handoff:
        nonlocal filed
        if current != item:
            return current
        filed = briefs.add_brief(escalation, now=moment, reuse_open=True)
        return replace(current, escalated=True)

    _ = handoffs.update_handoff(item.id, commit)
    if filed is not None:
        _ = briefs.wake_brief(filed)
    return True


def _chat_delivered(item: Handoff) -> bool:
    cur = None if item.inbox else handoffs.find_handoff(item.id)
    return item.inbox or (
        cur is not None and cur.delivered is not None and not cur.done
    )


def deliver_chat(item: Handoff, deliver_fn: DeliverFn, moment: float) -> int:
    """Deliver a chat-queued handoff and mark Oversee owed when unfenced."""
    if not divisions.is_chat_session(os.environ):
        return 0
    _, failed = deliver_fn(division=item.division, now=moment)
    for div_name in failed:
        print(
            f"agent-ops: failed to deliver handoff(s) for {div_name!r}", file=sys.stderr
        )
    if item.division == divisions.OVERSEE_DIVISION:
        with divisions.file_lock(handoffs.handoffs_dir() / "queues"):
            if not handoffs.oversee_inbox_fenced() and _chat_delivered(item):
                mark = wake.pointer_mark(item.division).with_suffix(".oversee-owed")
                divisions.atomic_write(mark, "chat")
    return int(bool(failed))


def ack_batch_items(
    target_div: str,
    items: Sequence[Handoff],
    ack_fn: AckFn,
    direction: owner_direct.OwnerDirection | None = None,
) -> tuple[int, list[dict[str, object]], str]:
    """Acknowledge ``items`` for ``target_div`` after verifying division ownership."""
    if not target_div:
        return 2, [], "Pass --division or set AGENT_OPS_DIVISION with --new/--all."
    targets = (("*", target_div), *((item.id, item.division) for item in items))
    for handoff, queue in targets:
        if not may_act(queue, direction):
            log_event("handoff-ack-refused", handoff=handoff, queue=queue)
            hint = owner_direct.hint(os.environ, divisions.standing_desk_reason)
            return (
                1,
                [],
                f"Only the receiving agent can acknowledge this handoff.{hint}",
            )
    done, changed = acknowledge_each(items, ack_fn)
    owner_direct.record_all(direction, "handoff ack", changed)
    receipts = [r.to_dict() for r in done]
    return 0, receipts, ""


def _parse_ack_ids(args: argparse.Namespace) -> list[str]:
    raw_ids = getattr(args, "ids", None)
    ids = [str(x) for x in raw_ids] if raw_ids else []
    if not ids and (single := str(getattr(args, "id", "") or "")):
        ids = [single]
    return ids


def _ack_id_list(ids: list[str], ack_id_fn: AckIdFn) -> tuple[int, object | None, str]:
    if len(ids) == 1:
        receipt = ack_id_fn(ids[0])
        return (0, receipt.to_dict(), "") if receipt is not None else (1, None, "")
    receipts = [r.to_dict() for hid in ids if (r := ack_id_fn(hid)) is not None]
    payload = {"acknowledged": receipts, "count": len(receipts)} if receipts else None
    return (0 if len(receipts) == len(ids) else 1), payload, ""


def run_ack(
    args: argparse.Namespace,
    *,
    select_fn: SelectFn,
    ack_item_fn: AckFn,
    ack_id_fn: AckIdFn,
    direction: owner_direct.OwnerDirection | None = None,
) -> tuple[int, object | None, str]:
    """Dispatch single, multi-ID, or ``--new``/``--all`` inbox acknowledgement."""
    ids = _parse_ack_ids(args)
    new_only = bool(getattr(args, "new_only", False))
    all_inbox = bool(getattr(args, "all_inbox", False))
    batch_mode = new_only or all_inbox
    if new_only and all_inbox:
        return 2, None, "Pass --new or --all, not both."
    if ids and batch_mode:
        return 2, None, "Pass handoff IDs or --new/--all, not both."
    if batch_mode:
        div, items = select_fn(str(getattr(args, "division", "") or ""), new_only)
        items, skipped = split_ready(items, evidence_from(args))
        code, receipts, error = ack_batch_items(div, items, ack_item_fn, direction)
        code = max(code, int(skipped))
        payload = None if error else {"acknowledged": receipts, "count": len(receipts)}
        return code, payload, error
    if not ids:
        return 2, None, "Pass one or more handoff IDs, or --new / --all."
    return _ack_id_list(ids, ack_id_fn)
