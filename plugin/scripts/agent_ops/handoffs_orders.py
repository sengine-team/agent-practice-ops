"""Delivery and reminder policy for handoffs and standing build orders."""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, handoffs, wake
from agent_ops.handoff_records import DuplicateHandoffError

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.declare import Run
    from agent_ops.handoffs import Handoff

REMIND_AFTER_S = 1800.0
MAX_REMINDERS = 3
ACTIVE_RUN_STATUSES = frozenset({"running", "paused", "wrapping-up"})

type RunLoader = Callable[[str], Run | None]


def order_text(item: Handoff) -> str:
    """Instructions a leader follows for a standing build order."""
    start = (
        f"agent-ops start {shlex.quote(item.run_length)} --title "
        f'{shlex.quote(item.title)} "<goal>" --plan <plan.md> --tick '
        f"--handoff {item.id}"
    )
    return (
        f"Standing build order {item.id}: complete the requested review, then run "
        f"`{start}` from the target repo. Group all ready work into units "
        "by module so the tick can continue it. Route owner decisions through the question tool. "
        f"When the run ends, start another if work is ready or run `agent-ops handoff done {item.id}`."
    )


def active_run(item: Handoff, now: float, load: RunLoader) -> str | None:
    """The first linked run that is still active at ``now``, or None."""
    for run_id in item.runs:
        run = load(run_id)
        if run is not None and run.status in ACTIVE_RUN_STATUSES and run.deadline > now:
            return run_id
    return None


def stalled(item: Handoff) -> bool:
    """True when an open standing order has used up its reminders."""
    return item.standing and item.done is None and item.reminders >= MAX_REMINDERS


def handoff_state(item: Handoff) -> str:
    parts = [item.division, item.status]
    if item.standing:
        overdue = ", stalled" if stalled(item) else ""
        runs = ", ".join(item.runs) if item.runs else "no runs"
        parts.append(f"standing {item.run_length}: {runs}{overdue}")
    return " | ".join(parts)


def delivery_ready(item: Handoff, moment: float, obsolete: set[str]) -> bool:
    """Check whether a queued handoff can wake its receiving desk."""
    if (item.done, item.delivered) != (None, None) or item.id in obsolete:
        return False
    if not item.after_handoff or moment - item.created >= REMIND_AFTER_S:
        return True
    try:
        dependency = handoffs.find_handoff(item.after_handoff)
    except DuplicateHandoffError:
        return False
    if dependency is None:
        return False
    return (
        dependency.done is not None or dependency_brief(dependency, moment) is not None
    )


def dependency_brief(dependency: Handoff, moment: float) -> briefs.Brief | None:
    """Find a result from the dependency owner that identifies this investigation."""
    reference = re.compile(rf"(?<![\w-]){re.escape(dependency.id)}(?![\w-])")
    for brief in briefs.list_briefs(dependency.division, include_resolved=True):
        if not dependency.created <= brief.created <= moment:
            continue
        if brief.run_id in dependency.runs or reference.search(
            f"{brief.title} {brief.summary}"
        ):
            return brief
    return None


def inbox_ready(item: Handoff, moment: float) -> bool:
    return (
        item.division != divisions.OVERSEE_DIVISION
        or item.delivered is not None
        or delivery_ready(
            item, moment, wake.obsolete_decision_receipts(divisions.state_path())
        )
    )


def pending_inbox(items: list[Handoff], moment: float) -> list[Handoff]:
    obsolete = wake.obsolete_decision_receipts(divisions.state_path())
    return [
        item
        for item in items
        if item.inbox
        and item.delivered is None
        and (
            item.division != divisions.OVERSEE_DIVISION
            or delivery_ready(item, moment, obsolete)
        )
    ]


def needs_reminder(item: Handoff, now: float, load: RunLoader) -> bool:
    """True when a delivered open standing order has had no active run for a while."""
    if not item.standing or item.done is not None or item.delivered is None:
        return False
    if stalled(item) or active_run(item, now, load) is not None:
        return False
    since = max(item.delivered, item.reminded or 0.0)
    return now - since >= REMIND_AFTER_S or _last_run_ended(item, load)


def _last_run_ended(item: Handoff, load: RunLoader) -> bool:
    """True when the order's newest run ended after the last reminder was sent."""
    if not item.runs:
        return False
    run = load(item.runs[-1])
    if run is None:
        return False
    return item.reminded is None or item.reminded < run.created


def reminder_line(item: Handoff) -> str:
    """One reminder bullet naming the order's runs so far."""
    runs = ", ".join(item.runs) or "none yet"
    return (
        f"- {item.id}: **{item.title}** — reminder {item.reminders + 1} of "
        f"{MAX_REMINDERS}. No run is active for this order (runs so far: {runs}). "
        + order_text(item)
    )
