"""Durable receipt bookkeeping and escalation for standing handoff reminders."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, handoffs, wake

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.handoffs import Handoff

    type DeliverFn = Callable[..., tuple[list[Handoff], list[str]]]


def reminder_key(item: Handoff) -> str:
    """Keep retries of one reminder generation on one durable message."""
    latest_run = item.runs[-1] if item.runs else "none"
    return f"reminder:{item.id}:{item.reminders + 1}:{latest_run}"


def record_reminder(
    item: Handoff, moment: float, *, stall_after: int
) -> Handoff | None:
    """Read the source update committed with its durable reminder message."""
    updated = handoffs.find_handoff(item.id)
    if updated is None or updated.reminders != item.reminders + 1:
        return None
    if updated.reminded == moment and updated.reminders >= stall_after:
        _brief_stalled(updated, moment)
    return updated


def _brief_stalled(item: Handoff, moment: float) -> None:
    _ = briefs.add_brief(
        briefs.BriefInput(
            division=item.division,
            title=f"Standing build order stalled: {item.title}",
            summary=(
                f"Handoff {item.id} got {item.reminders} reminders with no active run "
                f"(runs so far: {', '.join(item.runs) or 'none'}). Start a run with --handoff {item.id}, or "
                f"close it with `agent-ops handoff done {item.id}`."
            ),
            severity="blocker",
        ),
        now=moment,
    )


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
