"""Once-only T0 delivery of queued handoffs to standing division leaders."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from agent_ops import briefs, division_pause, divisions, handoffs, wake
from agent_ops import handoff_reminders as _reminders
from agent_ops import handoffs_orders as _orders
from agent_ops import inbox_cutover as _cutover
from agent_ops.runs import load_run, log_event

if TYPE_CHECKING:
    from agent_ops.commands import Runner

from agent_ops.handoff_delivery_notice import acknowledge_receipt as acknowledge_receipt
from agent_ops.handoff_delivery_notice import deliver_one as _deliver_one
from agent_ops.handoff_delivery_notice import wake_division as _wake_division


def _source_delivery_allowed(item: handoffs.Handoff) -> bool:
    return item.division != _cutover.OVERSEE or not _cutover.fenced(_cutover.OVERSEE)


def _record_delivery_result(
    item: handoffs.Handoff,
    result: wake.WakeResult,
    delivered: list[handoffs.Handoff],
    failed: list[str],
) -> None:
    if result.outcome == "queued":
        if (updated := handoffs.find_handoff(item.id)) is not None:
            delivered.append(updated)
    elif result.outcome == "failed" and item.division not in failed:
        failed.append(item.division)


type CheckNotice = Callable[[handoffs.Handoff, float], str]


def deliver_pending(
    check_notice: CheckNotice | None = None,
    *,
    division: str | None = None,
    now: float | None = None,
    herdr: Runner | None = None,
) -> tuple[list[handoffs.Handoff], list[str]]:
    """Queue each eligible handoff notice and record its delivery separately from receipt."""
    del herdr
    moment = time.time() if now is None else now
    folder = handoffs.handoffs_dir()
    obsolete, held = (
        wake.obsolete_decision_receipts(folder.parent),
        division_pause.paused(),
    )
    delivered: list[handoffs.Handoff] = []
    failed: list[str] = []
    pending: list[handoffs.Handoff] = []
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            pending.extend(
                h
                for h in handoffs.read_handoffs(path)
                if (not division or h.division == division)
                and h.division not in held
                and _source_delivery_allowed(h)
                and _orders.delivery_ready(h, moment, obsolete)
            )
    for item in sorted(pending, key=lambda h: handoffs.priority_rank(h.priority)):
        if check_notice is None:
            if item.decision_notice in ("inspection", "review"):
                continue
        elif (state := check_notice(item, moment)) != "current":
            # "unavailable" could not be judged, so it stays for a later pass.
            if state == "stale" and handoffs.mark_done(item.id, now=moment):
                log_event("handoff-stale-closed", handoff=item.id, queue=item.division)
            continue
        _record_delivery_result(item, _deliver_one(item, moment), delivered, failed)
    return delivered, failed


def _send_reminder(
    item: handoffs.Handoff,
    moment: float,
    load: _orders.RunLoader,
    live_runs: frozenset[str] | None,
) -> tuple[handoffs.Handoff | None, str | None]:
    current = handoffs.find_handoff(item.id)
    if (
        current is None
        or not _source_delivery_allowed(current)
        or not _orders.needs_reminder(current, moment, load, live_runs)
        or _reminders.escalate_if_notified(current, moment)
    ):
        return None, None
    lines = [
        f"Standing build order for division `{current.division}` has no active run:",
        _orders.reminder_line(current),
    ]
    opts = wake.WakeOptions(
        _reminders.reminder_episode_key(current),
        current.id,
        "open",
        current.reminders,
        current.runs,
        moment,
        provenance="handoff-reminder:" + current.id,
        pointer=True,
        priority=current.priority,
    )
    result = _wake_division(current, lines, opts)
    if result.outcome == "queued":
        return handoffs.recorded_reminder(current, moment), None
    return None, current.division if result.outcome == "failed" else None


def remind_standing(
    *,
    division: str | None = None,
    now: float | None = None,
    load: _orders.RunLoader = load_run,
    herdr: Runner | None = None,
) -> tuple[list[handoffs.Handoff], list[str]]:
    """Re-wake leaders whose standing build orders have no active run."""
    moment, held = time.time() if now is None else now, division_pause.paused()
    items = [
        i
        for i in handoffs.list_handoffs(division)
        if not i.inbox
        and i.division not in held
        and _orders.needs_reminder(i, moment, load, frozenset())
    ]
    live_runs = (
        divisions.observe_working_runs(herdr) if any(i.runs for i in items) else None
    )
    reminded: list[handoffs.Handoff] = []
    failed: dict[str, None] = {}
    for item in items:
        rem, fail = None, item.division  # kept if the send cannot read a file
        with briefs.skipping_unreadable():
            rem, fail = _send_reminder(item, moment, load, live_runs)
        if rem is not None:
            reminded.append(rem)
        if fail is not None:
            failed[fail] = None
    return reminded, list(failed)
