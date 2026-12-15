"""Report queued handoffs and notify eligible desks."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from agent_ops import config, divisions, handoffs, wake
from agent_ops import handoffs_orders as _orders
from agent_ops import message_delivery as _delivery
from agent_ops import message_pointer as _ptr
from agent_ops.commands import Runner, make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable
    from pathlib import Path


def _chat_owed(mark: Path) -> bool:
    try:
        return mark.read_text(encoding="utf-8").strip() == "chat"
    except OSError:
        return False


def message[T](run: Callable[[T], int], args: T, moment: float) -> int:
    """Run ``agent-ops message`` and wake Oversee when an owner chat queued it."""
    code = run(args)
    target, ovr = (
        str(getattr(args, "target", "") or "").strip(),
        divisions.OVERSEE_DIVISION,
    )
    ok = target != "check-stale" and handoffs.canonical_division(target) == ovr
    if code == 0 and ok and divisions.is_chat_session(os.environ):
        with divisions.file_lock(handoffs.handoffs_dir() / "queues"):
            if not handoffs.oversee_inbox_fenced():
                mark = wake.pointer_mark(ovr).with_suffix(".oversee-owed")
                divisions.atomic_write(mark, "chat")
        _ = _flush_oversee(moment)
    return code


def notify(args: Namespace, moment: float) -> tuple[str, int]:
    """Report unread notices and flush pointers after a handoff pass."""
    division = handoffs.canonical_division(str(args.division))
    is_add = getattr(args, "handoff_command", "") == "add"
    if is_add and not divisions.is_chat_session(os.environ):
        return division, 0
    try:
        inbox = handoffs.list_handoffs(division, inbox=True)
        unread = _orders.pending_inbox(inbox, moment)
        print(f"Inbox queued: {len(unread)} eligible unread notice(s).")
        results = _delivery.flush_pointers(division)
        if not division or division == divisions.OVERSEE_DIVISION:
            results += _flush_oversee(moment)
        print(f"Pane notified: {sum(r.typed for r in results)} pointer(s).")
        for result in results:
            print(f"  {_ptr.summary(result)}")
    except (handoffs.MigrationError, OSError) as exc:
        print(f"agent-ops: {exc}", file=sys.stderr)
        return division, 1
    return division, 0


def _enabled(owed: bool) -> bool:
    opt_in = owed or config.load_config().oversee_inbox_pointer
    return opt_in and not handoffs.oversee_inbox_fenced()


def _flush_oversee(moment: float) -> list[_ptr.PointerResult]:
    """Notify the singleton once when a delivery pass finds newly eligible notices."""
    queue = divisions.OVERSEE_DIVISION
    mark = wake.pointer_mark(queue).with_suffix(".oversee-owed")
    if not _enabled(_chat_owed(mark)):
        return []
    with divisions.file_lock(handoffs.handoffs_dir() / "queues"):
        owed = _chat_owed(mark)
        if not _enabled(owed):
            return []
        inbox = handoffs.list_handoffs(queue, inbox=True)
        return _notify_oversee(mark, queue, _orders.pending_inbox(inbox, moment), owed)


def _notify_oversee(
    mark: Path, queue: str, eligible: list[handoffs.Handoff], owed: bool
) -> list[_ptr.PointerResult]:
    prior = wake.notified_batches(queue)
    fresh = [i for i in eligible if i.id not in prior]
    if not fresh:
        mark.unlink(missing_ok=True)
        return []
    divisions.atomic_write(mark, "chat" if owed else queue)
    batch = wake.unread_batch(queue, eligible)
    all_ids, new_ids = tuple(i.id for i in eligible), tuple(i.id for i in fresh)
    desks = _ptr.Desks[Runner](
        owed=lambda: {queue: queue},
        unread=lambda _: batch,
        mark=lambda _: mark,
        resolve=_resolve_oversee,
        prompt=lambda h, n, b: wake.prompt_with_watermark(
            queue, new_ids, lambda: _prompt_oversee(h, n, b, owed), unread_ids=all_ids
        ),
        herdr=make_runner("herdr", seconds=5.0),
    )
    results = _ptr.flush(desks, queue)
    if not any(r.typed for r in results) and owed:
        divisions.atomic_write(mark, "chat")
    return results


def _prompt_oversee(herdr: Runner, name: str, body: str, owed: bool) -> str:
    msg = "Oversee inbox pointer is disabled or fenced"
    return prompt_agent(herdr, name, body) if _enabled(owed) else msg


def _resolve_oversee(
    _target: str, herdr: Runner
) -> tuple[JsonObject, Runner, str] | None:
    desk = divisions.oversee_desk(herdr, divisions.live_agents(herdr))
    reply = herdr(["agent", "get", desk.pane]) if desk else None
    data = loads_object(reply.stdout) if reply and reply.returncode == 0 else None
    res = data.get("result") if data else None
    agent = res.get("agent") if isinstance(res, JsonObject) else None
    if not (desk and isinstance(agent, JsonObject)):
        return None
    got = (agent.get("pane_id"), agent.get("name"), agent.get("workspace_id"))
    want = (desk.pane, divisions.OVERSEE_DIVISION, desk.workspace)
    return (agent, herdr, "") if got == want else None
