from __future__ import annotations

import os
import sys
import time
from typing import TYPE_CHECKING

from agent_ops import (
    config,
    desk_hook,
    desk_ready,
    division_pause,
    divisions,
    handoffs,
    wake,
)
from agent_ops import handoffs_orders as _orders
from agent_ops import message_delivery as _delivery
from agent_ops import message_pointer as _ptr
from agent_ops.commands import Runner, make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable, Sequence
    from pathlib import Path


def _oversee_owed(mark: Path) -> str:
    try:
        token = mark.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return token if token in ("chat", "wake") else ""


def _wake_missing_desks(results: Sequence[_ptr.PointerResult]) -> dict[str, str]:
    return {
        r.queue: desk_hook.wake(r.queue, "inbox")
        for r in results
        if all((not r.typed, r.detail.startswith("no Herdr agent matched")))
    }


def flush_oversee_wake(moment: float) -> None:
    """The timers' pass over every desk; paused divisions' work stays owed."""
    results = _delivery.flush_pointers(hold_paused=division_pause.TIMED_NOTICES)
    _ = _wake_missing_desks(results)
    _ = flush_oversee(moment)


def _flush_oversee_message(moment: float) -> None:
    ovr = divisions.OVERSEE_DIVISION
    try:
        if divisions.is_chat_session(os.environ):
            mark = wake.pointer_mark(ovr).with_suffix(".oversee-owed")
            _ = handoffs.mark_oversee_owed(mark, "chat")
        _ = flush_oversee(moment)
    except (handoffs.MigrationError, OSError, divisions.StateReadError) as exc:
        print(f"agent-ops: {exc}", file=sys.stderr)


def message(run: Callable[..., int], args: object, moment: float) -> int:
    return run(args, on_oversee=lambda: _flush_oversee_message(moment))


def notify(args: Namespace, moment: float) -> tuple[str, int]:
    division = handoffs.canonical_division(str(args.division))
    is_add = getattr(args, "handoff_command", "") == "add"
    if is_add and not divisions.is_chat_session(os.environ):
        return division, 0
    with divisions.deferred_unreadable() as item:  # the CLI files the blocker
        try:
            if not is_add:
                with item():  # still deliver the pointers
                    _ = desk_ready.wake_idle_ready(division, moment)
            unread = _orders.pending_inbox(
                handoffs.list_handoffs(division, inbox=True), moment
            )
            print(f"Inbox queued: {len(unread)} eligible unread notice(s).")
            texts = division_pause.timed_hold(getattr(args, "timed", False) is True)
            urgent = getattr(args, "urgent", False) is True
            results = (
                _delivery.flush_pointers(division, hold_paused=texts, urgent=True)
                if urgent
                else _delivery.flush_pointers(division, hold_paused=texts)
            )
            wake_outcomes = _wake_missing_desks(results)
            if not division or division == divisions.OVERSEE_DIVISION:
                results += flush_oversee(moment, urgent=urgent)
            print(f"Pane notified: {sum(r.typed for r in results)} pointer(s).")
            for result in results:
                out = wake_outcomes.get(result.queue, "")
                suffix = f" [wake: {out}]" * bool(out)
                print(f"  {_ptr.summary(result)}{suffix}")
        except (handoffs.MigrationError, OSError) as exc:
            print(f"agent-ops: {exc}", file=sys.stderr)
            return division, 1
        return division, 0


def _enabled(owed: bool) -> bool:
    opt_in = owed or config.load_config().oversee_inbox_pointer
    return opt_in and not handoffs.oversee_inbox_fenced()


def flush_oversee(
    moment: float | None = None,
    *,
    herdr: Runner | None = None,
    realert: str = "",
    urgent: bool = False,
) -> list[_ptr.PointerResult]:
    queue, ts = divisions.OVERSEE_DIVISION, time.time() if moment is None else moment
    mark = wake.pointer_mark(queue).with_suffix(".oversee-owed")
    with divisions.file_lock(handoffs.handoffs_dir() / "queues"):
        if _enabled(bool(token := _oversee_owed(mark))):
            inbox = handoffs.list_handoffs(queue, inbox=True)
            items = _orders.pending_inbox(inbox, ts)
            runner = herdr or make_runner("herdr", seconds=5.0)
            _ptr.release(mark, queue, wake.forget_notified)
            batch = wake.unread_batch(queue, items, realert=realert)
            unread = tuple(
                i.id for i in inbox if i.delivered is None and i.done is None
            )
            return _notify_oversee(unread, token, batch, runner, urgent=urgent)
    # A pointer that is off owes no alert.
    _ptr.release(mark, queue, wake.forget_notified)
    mark.with_suffix(".typing").unlink(missing_ok=True)
    mark.with_suffix(".focus-idle").unlink(missing_ok=True)
    return []


def _notify_oversee(
    unread_ids: tuple[str, ...],
    owed_token: str,
    batch: _ptr.UnreadBatch,
    herdr: Runner,
    *,
    urgent: bool = False,
) -> list[_ptr.PointerResult]:
    queue = divisions.OVERSEE_DIVISION
    mark = wake.pointer_mark(queue).with_suffix(".oversee-owed")
    owed = bool(owed_token)
    wake.keep_mark(mark, owed_token or queue)
    desks = _ptr.Desks[Runner](
        owed=lambda: {queue: queue},
        unread=lambda _: batch,
        mark=lambda _: mark,
        resolve=_resolve_oversee,
        prompt=lambda h, n, b: wake.prompt_with_watermark(
            queue,
            batch[0],
            lambda: wake.counted_send(
                queue,
                batch[0],
                lambda: _prompt_oversee(h, n, b, owed),
                _ptr.typed_nothing,
            ),
            unread_ids=unread_ids,
        ),
        herdr=herdr,
        record=lambda _, ids: wake.prompt_with_watermark(
            queue, ids, lambda: "", unread_ids=unread_ids
        ),
        forget=wake.forget_notified,
        urgent=urgent,
    )
    return _ptr.flush(desks, queue)


def _flush_queue(queue: str, herdr: Runner | None, realert: str) -> bool:
    results = (
        flush_oversee(herdr=herdr, realert=realert)
        if queue == divisions.OVERSEE_DIVISION
        else _delivery.flush_pointers(
            queue, herdr, hold_paused=division_pause.TIMED_NOTICES
        )
    )
    return any(
        r.queue == queue and r.typed and (not realert or realert in r.notified)
        for r in results
    )


wake.register_pointer_flusher(_flush_queue)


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
