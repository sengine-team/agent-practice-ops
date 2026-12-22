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
STALL_GRACE_S = 2 * REMIND_AFTER_S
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
        f"Standing build order {item.id} requests batches of `{item.run_length}`. "
        f"After review, group ready work by module and run `{start}` from the target repo. "
        "Use the question tool for owner decisions. If ready items remain, start the next requested batch. "
        f"When the work is complete, run `agent-ops handoff done {item.id}`."
    )


stalled = handoffs.stalled


def handoff_line(item: Handoff, moment: float) -> str:
    tag = handoffs.priority_prefix(item.priority)
    line = f"- {item.id}: {tag}**{item.title}** — {item.message}"
    if item.repo:
        line += f" [repo: {item.repo}]"
    if item.standing:
        line += " " + order_text(item)
    if item.after_handoff:
        line += f" Check dependency {item.after_handoff} and its current receipts."
        dependency = handoffs.find_handoff(item.after_handoff)
        if dependency and (brief := dependency_brief(item, dependency, moment)):
            line += f" Dependency brief {brief.id} triggered this follow-up."
    return line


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
        dependency.done is not None
        or dependency_brief(item, dependency, moment) is not None
    )


def dependency_brief(
    item: Handoff, dependency: Handoff, moment: float
) -> briefs.Brief | None:
    """Find a newer brief from the owner that declares the dependency closed."""
    if dependency.done is not None or moment - item.created >= REMIND_AFTER_S:
        return None
    closure = re.compile(
        rf"(?:closed|resolved) handoff {re.escape(dependency.id)}(?:\.(?:\s|$)|$)",
        re.IGNORECASE,
    )
    for brief in briefs.list_briefs(dependency.division, include_resolved=True):
        if item.created < brief.created <= moment and (
            closure.match(brief.title) or closure.match(brief.summary)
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


def needs_reminder(
    item: Handoff, now: float, load: RunLoader, live_runs: frozenset[str] | None
) -> bool:
    """True when a standing order is due for its notice or terminal escalation."""
    if not item.standing or item.done is not None or item.delivered is None:
        return False
    if stalled(item) or (
        item.runs and (live_runs is None or live_runs.intersection(item.runs))
    ):
        return False
    if not item.runs or item.reminded is not None:
        since = (
            item.reminded
            if item.reminded is not None
            else item.delivered + REMIND_AFTER_S
        )
        return now - since >= STALL_GRACE_S
    return now - item.delivered >= REMIND_AFTER_S or _last_run_ended(item, now, load)


def _last_run_ended(item: Handoff, now: float, load: RunLoader) -> bool:
    """True when the order's newest linked run has ended."""
    run = load(item.runs[-1])
    return run is not None and (
        run.status not in ACTIVE_RUN_STATUSES or now >= run.deadline
    )


def reminder_line(item: Handoff) -> str:
    """One reminder bullet naming the order's runs so far."""
    runs = ", ".join(item.runs) or "none yet"
    return (
        f"- {item.id}: **{item.title}**. No run is active for this order (runs so far: {runs}). "
        + order_text(item)
    )
