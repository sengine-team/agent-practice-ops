"""Once-only T0 delivery of queued handoffs to standing division leaders."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from agent_ops import (
    desk_hook,
    division_pause,
    divisions,
    handoff_reminders,
    handoffs,
    handoffs_orders,
    inbox_cutover,
    wake,
)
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
    """Keep source delivery out of fenced Oversee migrations and cutovers."""
    return item.division != inbox_cutover.OVERSEE or not inbox_cutover.fenced(
        inbox_cutover.OVERSEE
    )


def _wake_division(
    item: handoffs.Handoff, lines: list[str], opts: wake.WakeOptions
) -> wake.WakeResult:
    _ = desk_hook.wake(item.division, f"handoff {item.id}")
    div = divisions.load_divisions().get(item.division, item.division)
    target = "oversee" if item.division == "oversee" else divisions.agent_name(div)
    result = wake.wake_agent(
        target,
        "\n".join([*lines, _QUESTION_TOOL_LINE]),
        division=None if item.division == "oversee" else item.division,
        opts=opts,
    )
    if result.outcome == "failed":
        logging.getLogger(__name__).warning(
            "Waking %s: %s", item.division, result.detail
        )
    return result


def _handoff_line(item: handoffs.Handoff, moment: float) -> str:
    line = f"- {item.id}: **{item.title}** — {item.message}"
    if item.repo:
        line += f" [repo: {item.repo}]"
    if item.standing:
        line += " " + handoffs_orders.order_text(item)
    if item.after_handoff:
        line += f" Check dependency {item.after_handoff} and its current receipts."
        dependency = handoffs.find_handoff(item.after_handoff)
        if (
            dependency is not None
            and (brief := handoffs_orders.dependency_brief(dependency, moment))
            is not None
        ):
            line += f" Dependency brief {brief.id} triggered this follow-up."
    return line


def acknowledge_receipt(
    item: handoffs.Handoff, *, now: float
) -> handoffs.Handoff | None:
    """Record receipt of an inbox handoff, or of the notice that delivered a queue one."""
    if item.inbox:
        return handoffs.acknowledge(item, now=now)
    notice_id = wake.receipt_id(item.division, "", f"handoff:{item.id}")
    notice = handoffs.find_handoff(notice_id)
    if notice is not None and notice.inbox:
        _ = handoffs.acknowledge(notice, now=now)
    return item


def _deliver_one(
    item: handoffs.Handoff,
    now: float,
) -> wake.WakeResult:
    lines = [
        f"New handoff queued for division `{item.division}` "
        f"(mark finished with `agent-ops handoff done <id>`):",
        _handoff_line(item, now),
    ]
    return _wake_division(
        item,
        lines,
        wake.WakeOptions(
            now=now, key=f"handoff:{item.id}", source_id=item.id, pointer=True
        ),
    )


def _record_delivery_result(
    item: handoffs.Handoff,
    result: wake.WakeResult,
    delivered: list[handoffs.Handoff],
    failed: list[str],
) -> None:
    if result.outcome == "queued":
        updated = handoffs.find_handoff(item.id)
        if updated is not None:
            delivered.append(updated)
        return
    if result.outcome == "failed" and item.division not in failed:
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
    obsolete = wake.obsolete_decision_receipts(folder.parent)
    delivered: list[handoffs.Handoff] = []
    failed: list[str] = []
    held = division_pause.paused()
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            items = handoffs.read_handoffs(path)
            pending = [
                h
                for h in items
                if (not division or h.division == division)
                and h.division not in held
                and _source_delivery_allowed(h)
                and handoffs_orders.delivery_ready(h, moment, obsolete)
            ]
        if not pending:
            continue
        for item in pending:
            _record_delivery_result(item, _deliver_one(item, moment), delivered, failed)
    return delivered, failed


def _send_reminder(
    item: handoffs.Handoff,
    moment: float,
    load: handoffs_orders.RunLoader,
) -> tuple[handoffs.Handoff | None, str | None]:
    current = handoffs.find_handoff(item.id)
    if (
        current is None
        or not _source_delivery_allowed(current)
        or not handoffs_orders.needs_reminder(current, moment, load)
    ):
        return None, None
    result = _wake_division(
        current,
        [
            f"Standing build order for division `{current.division}` has no active run:",
            handoffs_orders.reminder_line(current),
        ],
        wake.WakeOptions(
            now=moment,
            key=handoff_reminders.reminder_key(current),
            source_id=current.id,
            source_state="open",
            source_generation=current.reminders,
            source_runs=current.runs,
            pointer=True,
        ),
    )
    if result.outcome == "queued":
        return handoff_reminders.record_reminder(
            current, moment, stall_after=handoffs_orders.MAX_REMINDERS
        ), None
    return None, current.division if result.outcome == "failed" else None


def remind_standing(
    *,
    division: str | None = None,
    now: float | None = None,
    load: handoffs_orders.RunLoader = load_run,
) -> tuple[list[handoffs.Handoff], list[str]]:
    """Re-wake leaders whose standing build orders have no active run.

    Queue reminders in the leader's inbox. The final reminder also files a blocker brief.
    """
    moment = time.time() if now is None else now
    due: dict[str, list[handoffs.Handoff]] = {}
    held = division_pause.paused()
    for item in handoffs.list_handoffs(division):
        if (
            not item.inbox
            and item.division not in held
            and _source_delivery_allowed(item)
            and handoffs_orders.needs_reminder(item, moment, load)
        ):
            due.setdefault(item.division, []).append(item)
    reminded: list[handoffs.Handoff] = []
    failed: list[str] = []
    for items in due.values():
        for item in items:
            reminded_item, failed_division = _send_reminder(item, moment, load)
            if reminded_item is not None:
                reminded.append(reminded_item)
            if failed_division is not None and failed_division not in failed:
                failed.append(failed_division)
    return reminded, failed
