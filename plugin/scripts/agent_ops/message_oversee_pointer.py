"""Deliver optional Oversee inbox pointers through the shared desk gate."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    handoffs,
    handoffs_orders,
    inbox_cutover,
    message_idle,
    message_pointer,
    wake,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.host_config import load_host_config

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


def flush(moment: float) -> list[message_pointer.PointerResult]:
    """Notify the singleton once when a delivery pass finds newly eligible notices."""
    queue = inbox_cutover.OVERSEE
    if not _oversee_pointer_enabled():
        return []
    mark = wake.pointer_mark(queue).with_suffix(".oversee-owed")
    with divisions.file_lock(mark):
        if not _oversee_pointer_enabled():
            return []
        unread = handoffs_orders.pending_inbox(
            handoffs.list_handoffs(queue, inbox=True), moment
        )
        return _notify_oversee(mark, queue, {item.id for item in unread})


def _oversee_pointer_enabled() -> bool:
    return load_host_config().oversee_inbox_pointer and not inbox_cutover.fenced(
        inbox_cutover.OVERSEE
    )


def _notify_oversee(
    mark: Path, queue: str, unread: set[str]
) -> list[message_pointer.PointerResult]:
    receipt = mark.with_suffix(".notified")
    prior = {
        key
        for row in divisions.read_json_list(receipt)
        if isinstance(key := row.get("id"), str)
    }
    if not unread.difference(prior):
        mark.unlink(missing_ok=True)
        return []
    divisions.atomic_write(mark, queue)
    desks = message_pointer.Desks[Runner](
        owed=lambda: {queue: queue},
        unread=lambda _: len(unread),
        mark=lambda _: mark,
        resolve=_resolve_oversee,
        prompt=_prompt_oversee,
        herdr=make_runner("herdr"),
    )
    results = message_pointer.flush(desks, queue)
    if any(result.typed for result in results):
        divisions.write_json_list(receipt, [{"id": key} for key in sorted(unread)])
    return results


def _prompt_oversee(herdr: Runner, name: str, body: str) -> str:
    if not _oversee_pointer_enabled():
        return "Oversee inbox pointer is disabled or fenced"
    return prompt_agent(herdr, name, body)


def _resolve_oversee(
    _target: str, herdr: Runner
) -> tuple[JsonObject, Runner, str] | None:
    desk = divisions.oversee_desk(herdr, divisions.live_agents(herdr))
    if desk is None:
        return None
    resolved = message_idle.resolve_herdr_target(inbox_cutover.OVERSEE, herdr)
    if resolved is None or resolved[0].get("pane_id") != desk.pane or resolved[2]:
        return None
    return resolved
