"""Durable receipt bookkeeping and escalation for standing handoff reminders."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import briefs, handoffs

if TYPE_CHECKING:
    from agent_ops.handoffs import Handoff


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
