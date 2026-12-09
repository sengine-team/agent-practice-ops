"""Once-only T0 delivery of queued handoffs to standing division leaders."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs, wake

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def _deliver_group(
    div_name: str,
    pending: list[handoffs.Handoff],
    transport: wake.WakeTransport,
) -> wake.WakeResult:
    loaded = divisions.load_divisions()
    div = loaded.get(div_name)
    target_div = div if div is not None else div_name
    target_agent = divisions.agent_name(target_div)
    lines = [
        f"New handoff(s) queued for division `{div_name}` "
        "(mark finished with `agent-ops handoff done <id>`):"
    ]
    lines.extend(
        f"- {h.id}: **{h.title}** — {h.message}"
        + (f" [repo: {h.repo}]" if h.repo else "")
        for h in pending
    )
    lines.append(
        "If owner input or a decision is needed, use the built-in multiple-choice "
        "question tool (`ask_question` in Antigravity / `AskUserQuestion` where available) "
        "rather than only plain chat text."
    )
    return wake.wake_agent(
        target_agent,
        "\n".join(lines),
        division=div_name,
        wake_if_sleeping=True,
        opts=wake.WakeOptions(transport=transport),
    )


def _mark_delivered(
    div_name: str, done_ids: set[str], moment: float
) -> list[handoffs.Handoff]:
    path = handoffs.division_file(div_name)
    updated: list[handoffs.Handoff] = []
    marked_list: list[handoffs.Handoff] = []
    for entry in handoffs.read_handoffs(path):
        if entry.id in done_ids:
            marked = handoffs.Handoff(
                entry.id,
                entry.division,
                entry.title,
                entry.message,
                entry.created,
                entry.repo,
                delivered=moment,
                done=entry.done,
            )
            updated.append(marked)
            marked_list.append(marked)
        else:
            updated.append(entry)
    handoffs.write_handoffs(path, updated)
    return marked_list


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
    xport = (
        wake.HerdrWakeTransport(herdr=herdr, ops_runner=ops_runner)
        if transport is None
        else transport
    )
    folder = handoffs.handoffs_dir()
    if not folder.is_dir():
        return [], []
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
