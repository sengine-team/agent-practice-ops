"""Handoff delivery notice."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import TYPE_CHECKING

from agent_ops import desk_hook, divisions, handoffs, wake
from agent_ops import handoffs_orders as _orders

if TYPE_CHECKING:
    from collections.abc import Sequence

type AckOne = Callable[[handoffs.Handoff], handoffs.Handoff | None]

_QUESTION_TOOL_LINE = (
    "For Herdr decision handoffs, coordinate any genuine owner choice through General Staff. "
    f"{divisions.OWNER_QUESTION_ROUTE}"
)


def wake_division(
    item: handoffs.Handoff, lines: list[str], opts: wake.WakeOptions
) -> wake.WakeResult:
    _ = desk_hook.wake(item.division, f"handoff {item.id}")
    target, queue, head = handoffs.delivery_target(item.division, item.id)
    body = "\n".join([*head, *lines, _QUESTION_TOOL_LINE])
    result = wake.wake_agent(target, body, division=queue, opts=opts)
    _ = head and result.outcome == "queued" and wake.mark_oversee_owed()
    if result.outcome == "failed":
        logging.getLogger(__name__).warning(
            "Waking %s: %s", item.division, result.detail
        )
    return result


def _ack_notice(item: handoffs.Handoff, now: float) -> handoffs.Handoff | None:
    from agent_ops import inbox_delivery

    return inbox_delivery.receive(
        item, os.environ.get("CLAUDE_CODE_SESSION_ID", ""), now=now
    )


def acknowledge_receipt(
    item: handoffs.Handoff, *, now: float, close: bool = False
) -> handoffs.Handoff | None:
    if item.inbox:
        return _ack_notice(item, now)
    notice = handoffs.find_delivery_notice(item, wake.receipt_id)
    if notice is not None:
        _ = (
            handoffs.mark_done(notice.id, now=now)
            if close
            else _ack_notice(notice, now)
        )
    return item


def receipt_pending(item: handoffs.Handoff, *, close: bool = False) -> bool:
    """Whether ``acknowledge_receipt`` (after completion, if ``close``) changes state."""
    if close and item.done is None:
        return True
    target = (
        item if item.inbox else handoffs.find_delivery_notice(item, wake.receipt_id)
    )
    if target is None:
        return False
    return (target.done if close else target.delivered) is None


def acknowledge_each(
    items: Sequence[handoffs.Handoff], ack: AckOne
) -> tuple[list[handoffs.Handoff], list[handoffs.Handoff]]:
    """Acknowledge each item; return the receipts and those that changed state."""
    pending = {item.id for item in items if receipt_pending(item)}
    done = [r for item in items if (r := ack(item)) is not None]
    return done, [r for r in done if r.id in pending]


def deliver_one(item: handoffs.Handoff, now: float) -> wake.WakeResult:
    prefix = handoffs.elevated_prefix(item.priority)
    lines = [
        f"{prefix}New handoff queued for division `{item.division}` "
        "(mark finished with `agent-ops handoff done <id>`):",
        _orders.handoff_line(item, now),
        "While the division is on, use the Oversee skill to dispatch ready, independent handoffs, reviews, backlog, and garden fixes in parallel this turn within authorization, RAM, and quota.",
    ]
    if item.live_hosts:
        lines.append(
            f"Record merged, installed and verified evidence via agent-ops handoff rollout for {', '.join(item.live_hosts)}."
        )
    opts = wake.WakeOptions(
        f"handoff:{item.id}",
        item.id,
        now=now,
        pointer=True,
        priority=item.priority,
        provenance="handoff-delivery:" + item.id,
    )
    return wake_division(item, lines, opts)
