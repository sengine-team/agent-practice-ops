"""Once-only T0 delivery of queued handoffs to standing division leaders."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from agent_ops import desk_hook, division_pause, divisions, handoffs, wake
from agent_ops import handoff_reminders as _reminders
from agent_ops import handoffs_orders as _orders
from agent_ops import inbox_cutover as _cutover
from agent_ops.runs import load_run

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_QUESTION_TOOL_LINE = (
    "For Herdr decision handoffs, coordinate any genuine owner choice through General Staff. "
    "For other handoffs needing owner input, use the built-in multiple-choice "
    "question tool (`ask_question` in Antigravity / `AskUserQuestion` where available) "
    "rather than only plain chat text."
)


def _source_delivery_allowed(item: handoffs.Handoff) -> bool:
    return item.division != _cutover.OVERSEE or not _cutover.fenced(_cutover.OVERSEE)


def _wake_division(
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


def _handoff_line(item: handoffs.Handoff, moment: float) -> str:
    tag = handoffs.priority_prefix(item.priority)
    line = f"- {item.id}: {tag}**{item.title}** — {item.message}"
    if item.repo:
        line += f" [repo: {item.repo}]"
    if item.standing:
        line += " " + _orders.order_text(item)
    if item.after_handoff:
        line += f" Check dependency {item.after_handoff} and its current receipts."
        dependency = handoffs.find_handoff(item.after_handoff)
        if (
            dependency is not None
            and (brief := _orders.dependency_brief(item, dependency, moment))
            is not None
        ):
            line += f" Dependency brief {brief.id} triggered this follow-up."
    return line


def acknowledge_receipt(
    item: handoffs.Handoff, *, now: float
) -> handoffs.Handoff | None:
    if item.inbox:
        return handoffs.acknowledge(item, now=now)
    notice = handoffs.find_delivery_notice(item, wake.receipt_id)
    if notice is not None:
        _ = handoffs.acknowledge(notice, now=now)
    return item


def _deliver_one(item: handoffs.Handoff, now: float) -> wake.WakeResult:
    prefix = handoffs.elevated_prefix(item.priority)
    lines = [
        f"{prefix}New handoff queued for division `{item.division}` "
        "(mark finished with `agent-ops handoff done <id>`):",
        _handoff_line(item, now),
        "While the division is on, use the Oversee skill to dispatch ready, independent handoffs, reviews, backlog, and garden fixes in parallel this turn within authorization, RAM, and quota.",
    ]
    opts = wake.WakeOptions(
        f"handoff:{item.id}", item.id, now=now, pointer=True, priority=item.priority
    )
    return _wake_division(item, lines, opts)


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


def deliver_pending(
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
        rem, fail = _send_reminder(item, moment, load, live_runs)
        if rem is not None:
            reminded.append(rem)
        if fail is not None:
            failed[fail] = None
    return reminded, list(failed)
