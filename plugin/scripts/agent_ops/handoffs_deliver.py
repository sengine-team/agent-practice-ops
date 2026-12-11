"""Once-only T0 delivery of queued handoffs to standing division leaders."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, handoffs, handoffs_orders, wake
from agent_ops.runs import load_run

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_QUESTION_TOOL_LINE = (
    "For Herdr decision handoffs, coordinate any genuine owner choice through General Staff. "
    "For other handoffs needing owner input, use the built-in multiple-choice "
    "question tool (`ask_question` in Antigravity / `AskUserQuestion` where available) "
    "rather than only plain chat text."
)


def _wake_division(
    div_name: str, lines: list[str], transport: wake.WakeTransport
) -> wake.WakeResult:
    div = divisions.load_divisions().get(div_name, div_name)
    target = "oversee" if div_name == "oversee" else divisions.agent_name(div)
    result = wake.wake_agent(
        target,
        "\n".join([*lines, _QUESTION_TOOL_LINE]),
        division=None if div_name == "oversee" else div_name,
        opts=wake.WakeOptions(transport=transport),
    )
    if result.outcome == "failed":
        logging.getLogger(__name__).warning("Waking %s: %s", div_name, result.detail)
    return result


def _handoff_line(item: handoffs.Handoff) -> str:
    line = f"- {item.id}: **{item.title}** — {item.message}"
    if item.repo:
        line += f" [repo: {item.repo}]"
    if item.standing:
        line += " " + handoffs_orders.order_text(item)
    return line


def _deliver_group(
    div_name: str,
    pending: list[handoffs.Handoff],
    transport: wake.WakeTransport,
) -> wake.WakeResult:
    lines = [
        f"New handoff(s) queued for division `{div_name}` "
        "(mark finished with `agent-ops handoff done <id>`):",
        *map(_handoff_line, pending),
    ]
    return _wake_division(div_name, lines, transport)


def _mark_delivered(
    div_name: str, done_ids: set[str], moment: float
) -> list[handoffs.Handoff]:
    path = handoffs.division_file(div_name)
    updated: list[handoffs.Handoff] = []
    marked_list: list[handoffs.Handoff] = []
    for entry in handoffs.read_handoffs(path):
        if entry.id in done_ids:
            marked = replace(entry, delivered=moment)
            updated.append(marked)
            marked_list.append(marked)
        else:
            updated.append(entry)
    handoffs.write_handoffs(path, updated)
    return marked_list


def _transport(
    transport: wake.WakeTransport | None, herdr: Runner | None, ops: Runner | None
) -> wake.WakeTransport:
    return transport or wake.HerdrWakeTransport(herdr=herdr, ops_runner=ops)


def deliver_pending(
    *,
    division: str | None = None,
    now: float | None = None,
    herdr: Runner | None = None,
    ops_runner: Runner | None = None,
    transport: wake.WakeTransport | None = None,
) -> tuple[list[handoffs.Handoff], list[str]]:
    """Deliver all undelivered handoffs under per-division lock; return (sent, failed)."""
    moment = time.time() if now is None else now
    xport = _transport(transport, herdr, ops_runner)
    folder = handoffs.handoffs_dir()
    obsolete = wake.obsolete_decision_receipts(folder.parent)
    delivered: list[handoffs.Handoff] = []
    failed: list[str] = []
    for path in sorted(folder.glob("*.json")):
        with divisions.file_lock(path):
            items = handoffs.read_handoffs(path)
            pending = [
                h
                for h in items
                if h.done is None
                and h.delivered is None
                and h.id not in obsolete
                and (not division or h.division == division)
            ]
            if not pending:
                continue
            div_name = pending[0].division
            res = _deliver_group(div_name, pending, xport)
            if res.outcome in ("started", "prompted"):
                delivered.extend(
                    _mark_delivered(div_name, {h.id for h in pending}, moment)
                )
            elif res.outcome == "failed":
                failed.append(div_name)
    return delivered, failed


def _count_reminder(seen: handoffs.Handoff, moment: float) -> handoffs.Handoff | None:
    """Record one sent reminder unless the order changed since it was read."""

    def change(current: handoffs.Handoff) -> handoffs.Handoff:
        if current.done is not None or current.runs != seen.runs:
            return current
        return replace(current, reminded=moment, reminders=current.reminders + 1)

    return handoffs.update_handoff(seen.id, change)


def _brief_stalled(item: handoffs.Handoff, moment: float) -> None:
    """File one blocker brief when an order's last reminder goes unanswered."""
    runs = ", ".join(item.runs) if item.runs else "none"
    _ = briefs.add_brief(
        briefs.BriefInput(
            division=item.division,
            title=f"Standing build order stalled: {item.title}",
            summary=(
                f"Handoff {item.id} got {item.reminders} reminders with no active run "
                f"(runs so far: {runs}). Start a run with --handoff {item.id}, or "
                f"close it with `agent-ops handoff done {item.id}`."
            ),
            severity="blocker",
        ),
        now=moment,
    )


def _record_reminders(items: list[handoffs.Handoff], moment: float) -> None:
    for item in items:
        updated = _count_reminder(item, moment)
        if (
            updated is not None
            and updated.reminded == moment
            and handoffs_orders.stalled(updated)
        ):
            _brief_stalled(updated, moment)


def remind_standing(
    *,
    division: str | None = None,
    now: float | None = None,
    transport: wake.WakeTransport | None = None,
    load: handoffs_orders.RunLoader = load_run,
) -> tuple[list[handoffs.Handoff], list[str]]:
    """Re-wake leaders whose standing build orders have no active run.

    A busy or blocked leader is left alone and retried on the next pass. The
    reminder that uses up an order's last one also files a blocker brief.
    """
    moment = time.time() if now is None else now
    xport = _transport(transport, None, None)
    due: dict[str, list[handoffs.Handoff]] = {}
    for item in handoffs.list_handoffs(division):
        if handoffs_orders.needs_reminder(item, moment, load):
            due.setdefault(item.division, []).append(item)
    reminded: list[handoffs.Handoff] = []
    failed: list[str] = []
    for div_name, items in due.items():
        lines = [
            f"Standing build order(s) for division `{div_name}` have no active run:",
            *map(handoffs_orders.reminder_line, items),
        ]
        res = _wake_division(div_name, lines, xport)
        if res.outcome in ("started", "prompted"):
            _record_reminders(items, moment)
            reminded.extend(items)
        elif res.outcome == "failed":
            failed.append(div_name)
    return reminded, failed
