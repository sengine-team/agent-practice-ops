"""Standing build orders: handoffs that keep a division building until its list is done.

A handoff queued with ``--run <length>`` orders the division leader to wrap its
ready items into a ticked run started with ``agent-ops start ... --handoff <id>``.
While the order is open and none of its linked runs is active, ``handoff deliver``
re-wakes the leader at most ``MAX_REMINDERS`` times, ``REMIND_AFTER_S`` apart.
"""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.declare import Run
    from agent_ops.handoffs import Handoff

REMIND_AFTER_S = 1800.0
MAX_REMINDERS = 3
ACTIVE_RUN_STATUSES = frozenset({"running", "paused", "wrapping-up"})

type RunLoader = Callable[[str], Run | None]


def start_command(item: Handoff) -> str:
    """The exact ``agent-ops start`` line that links a run to ``item``."""
    return (
        f"agent-ops start {shlex.quote(item.run_length)} --title "
        f'{shlex.quote(item.title)} "<goal>" --plan <plan.md> --tick '
        f"--handoff {item.id}"
    )


def order_text(item: Handoff) -> str:
    """Instructions a leader follows for a standing build order."""
    return (
        f"Standing build order {item.id}: after any review the message asks for, put "
        "every ready-to-build item into one bounded ticked run, split into units along "
        "module boundaries, so building continues on the tick timer after your turn "
        f"ends. From the target repo run `{start_command(item)}`. Do not stop after "
        "one round of workers. Items that need an owner decision stay out of the run "
        "and go to the owner with the question tool. When a run ends and ready items "
        "remain, start the next run the same way. When nothing ready remains, run "
        f"`agent-ops handoff done {item.id}`."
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
    state = "done" if item.done else ("delivered" if item.delivered else "queued")
    parts = [item.division, state]
    if item.standing:
        overdue = ", stalled" if stalled(item) else ""
        runs = ", ".join(item.runs) if item.runs else "no runs"
        parts.append(f"standing {item.run_length}: {runs}{overdue}")
    return " | ".join(parts)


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
    runs = ", ".join(item.runs) if item.runs else "none yet"
    return (
        f"- {item.id}: **{item.title}** — reminder {item.reminders + 1} of "
        f"{MAX_REMINDERS}. No run is active for this order (runs so far: {runs}). "
        + order_text(item)
    )
