"""Report queued handoffs and notify eligible desks."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from agent_ops import (
    config,
    divisions,
    handoffs,
    handoffs_orders,
    message_delivery,
    message_pointer,
    wake,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from pathlib import Path


def notify(query: str, moment: float) -> tuple[str, int]:
    """Report unread notices and flush pointers after the handoff pass."""
    division = handoffs.canonical_division(query)
    try:
        unread = handoffs_orders.pending_inbox(
            handoffs.list_handoffs(division, inbox=True), moment
        )
        print(f"Inbox queued: {len(unread)} eligible unread notice(s).")
        results = message_delivery.flush_pointers(division)
        if not division or division == divisions.OVERSEE_DIVISION:
            results += _flush_oversee(moment)
        print(f"Pane notified: {sum(result.typed for result in results)} pointer(s).")
        for result in results:
            print(f"  {message_pointer.summary(result)}")
    except (handoffs.MigrationError, OSError) as exc:
        print(f"agent-ops: {exc}", file=sys.stderr)
        return division, 1
    return division, 0


def _flush_oversee(moment: float) -> list[message_pointer.PointerResult]:
    """Notify the singleton once when a delivery pass finds newly eligible notices."""
    queue = divisions.OVERSEE_DIVISION
    if not _oversee_pointer_enabled():
        return []
    mark = wake.pointer_mark(queue).with_suffix(".oversee-owed")
    with divisions.file_lock(handoffs.handoffs_dir() / "queues"):
        if not _oversee_pointer_enabled():
            return []
        unread = handoffs_orders.pending_inbox(
            handoffs.list_handoffs(queue, inbox=True), moment
        )
        return _notify_oversee(mark, queue, {item.id for item in unread})


def _oversee_pointer_enabled() -> bool:
    return (
        config.load_config().oversee_inbox_pointer
        and not handoffs.oversee_inbox_fenced()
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
        herdr=make_runner("herdr", seconds=5.0),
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
    reply = herdr(["agent", "get", desk.pane])
    data = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = data.get("result") if data is not None else None
    agent = result.get("agent") if isinstance(result, JsonObject) else None
    if not isinstance(agent, JsonObject) or agent.get("pane_id") != desk.pane:
        return None
    if (
        agent.get("name") != divisions.OVERSEE_DIVISION
        or agent.get("workspace_id") != desk.workspace
    ):
        return None
    return agent, herdr, ""
