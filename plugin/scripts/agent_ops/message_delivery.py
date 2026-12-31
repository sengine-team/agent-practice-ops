from __future__ import annotations

import time
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING

from agent_ops import (
    desk_hook,
    message_ceiling,
    message_held,
    message_hold,
    pointer_retire,
    wake,
)
from agent_ops import message as _msg
from agent_ops import message_composer as composer
from agent_ops import message_pointer as pointer
from agent_ops import message_receipts as _rcpt
from agent_ops.commands import make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.message_idle import deliver_idle, resolve_herdr_target, resolve_on_runner

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject
    from agent_ops.message import DeliveryRequest, MessageResult
    from agent_ops.message_pointer import PointerResult
    from agent_ops.message_receipts import DeliveryMode, MessageReceipt


# No new send starts later, so a pass waits about 30 s with the last desk's 5.
_PASS_WAIT_S = 25.0


@dataclass(frozen=True)
class SendOptions:
    delivery: str = "idle-only"
    timeout_minutes: int = 0
    receipt_id: str = ""
    now: float | None = None
    root: Path | None = None
    direct_idle: bool = False


@dataclass(frozen=True)
class TrackedResult:
    result: MessageResult
    receipt_id: str
    delivery_mode: str
    receipt_state: str
    timeout_minutes: int
    escalation_state: str
    priority: str = "normal"

    def as_json(self) -> dict[str, object]:
        return {
            **self.result.as_json(),
            "receipt_id": self.receipt_id,
            "delivery_mode": self.delivery_mode,
            "receipt_state": self.receipt_state,
            "timeout_minutes": self.timeout_minutes,
            "escalation_state": self.escalation_state,
            "priority": self.priority,
        }


def add_flags(cmd: argparse.ArgumentParser) -> None:
    d_h = "idle-only holds for idle empty composer; force interrupts"
    t_h = "stale-message timeout; 0 uses host.toml or 10"
    _ = cmd.add_argument(
        "--delivery", choices=("idle-only", "force"), default="idle-only", help=d_h
    )
    _ = cmd.add_argument("--timeout-minutes", type=int, default=0, help=t_h)


def send(req: DeliveryRequest, options: SendOptions | None = None) -> TrackedResult:
    opts = SendOptions() if options is None else options
    mode: DeliveryMode = "force" if opts.delivery == "force" else "idle-only"
    mins = _rcpt.timeout_minutes(opts.timeout_minutes)
    draft = _rcpt.NewReceipt(
        req.target, req.subject, req.body, req.kind, mode, mins, req.priority
    )
    rec = _rcpt.open_receipt(
        draft, now=opts.now, root=opts.root, receipt_id=opts.receipt_id
    )
    # A keyed receipt whose earlier text may have arrived cannot take a new one.
    if rec.status == "uncertain" and (rec.subject, rec.body) != (req.subject, req.body):
        digest = _rcpt.new_id(req.target, req.subject, 0.0, req.body)[2:10]
        rec = _rcpt.open_receipt(
            draft, now=opts.now, root=opts.root, receipt_id=f"{rec.id}-{digest}"
        )
    with _rcpt.send_lock(rec.id, opts.root):
        cur = _rcpt.load_receipt(rec.id, root=opts.root) or rec
        st = cur
        if cur.state == "delivered":
            res = _msg.ok_result(
                req, "receipt", "sent", cur.detail or "already delivered"
            )
        elif not _rcpt.undelivered(cur):
            res = _msg.failure(
                req.target,
                req.kind,
                _msg.FailureSpec(cur.detail, status=cur.status or cur.state),
            )
        else:
            div = composer.owner_division(req.target)
            if div != cur.division:
                cur = _rcpt.update_receipt(
                    cur, _rcpt.ReceiptUpdate(division=div), root=opts.root
                )
            req = replace(
                req,
                marker=f"\n\n[notice {cur.id}]",
                before_prompt=partial(_typing, cur, req, opts.root),
            )
            res = (
                _check_arrival(req, cur, opts)
                if cur.status == "uncertain"
                else _route(req, mode, cur, opts)
            )
            cur = _rcpt.load_receipt(cur.id, root=opts.root) or cur
            st = _store_result(cur, res, root=opts.root)
            message_held.list_waiting(req, st, opts.root)
        return TrackedResult(
            res,
            st.id,
            st.delivery_mode,
            st.state,
            st.timeout_minutes,
            st.escalation_state,
            st.priority,
        )


def _typing(rec: MessageReceipt, req: DeliveryRequest, root: Path | None) -> None:
    """Store what is about to be typed as uncertain, in case this process dies."""
    detail = "arrival uncertain, not resent; check the pane: stopped while typing"
    typed = replace(rec, subject=req.subject, body=req.body)
    update = _rcpt.ReceiptUpdate(state="held", detail=detail, status="uncertain")
    _ = _rcpt.update_receipt(typed, update, root=root)


def _retryable(
    req: DeliveryRequest, detail: str, *, exit_code: int = 1
) -> MessageResult:
    return _msg.failure(
        req.target,
        req.kind,
        _msg.FailureSpec(
            detail, retryable=True, status="retryable", exit_code=exit_code
        ),
    )


def _route(
    req: DeliveryRequest, mode: DeliveryMode, receipt: MessageReceipt, opts: SendOptions
) -> MessageResult:
    herdr = make_runner("herdr") if req.herdr is None else req.herdr
    if req.kind == "wake" or _msg.is_oversee_target(
        req.target.strip(), herdr, _msg.walky_inventory(req.collie)
    ):
        _ = desk_hook.wake(req.target if req.kind == "wake" else "", "message")
        return _msg.deliver(req)
    resolved = _resolve_worker(req, herdr, opts.root)
    if isinstance(resolved, _msg.MessageResult):
        return resolved
    if mode == "force":
        return message_hold.force_prompt(req, resolved, receipt.state == "held")
    if resolved is None:
        return _retryable(
            req, f"{req.target} pane could not be resolved; held until it is idle"
        )
    agent, target_herdr, machine = resolved
    hold = pointer.idle_hold(req.target, agent, target_herdr)
    if not hold and opts.direct_idle and agent.get("interactive_ready") is not True:
        hold = f"{req.target} is not interactive-ready"
    if hold:
        return _retryable(req, hold, exit_code=0)
    return (
        deliver_idle(req, target_herdr, resolved)
        if machine or opts.direct_idle
        else _msg.deliver(req)
    )


def _check_arrival(
    req: DeliveryRequest, receipt: MessageReceipt, opts: SendOptions
) -> MessageResult:
    herdr = make_runner("herdr") if req.herdr is None else req.herdr
    resolved = _resolve_worker(req, herdr, opts.root)
    return message_hold.check(req, resolved, receipt.detail)


def _resolve_worker(
    req: DeliveryRequest, herdr: Runner, root: Path | None
) -> tuple[JsonObject, Runner, str] | MessageResult | None:
    dispatch = composer.dispatch_target(req.target.strip(), herdr, root)
    if dispatch is False:
        return _retryable(req, "recorded dispatch host could not be resolved")
    if dispatch is None:
        return resolve_herdr_target(req.target, herdr)
    row, runner, machine = dispatch
    pane = _msg.text_field(row.get("pane"))
    if composer.pane_absent(runner, pane):
        if dispatch_id := _msg.text_field(row.get("dispatch_id")):
            return composer.target_gone(req, row, dispatch_id, root)
        return _retryable(req, "missing dispatch ID for absent worker pane")
    agent = resolve_on_runner(pane, runner)
    return (agent, runner, machine) if agent is not None else None


def _store_result(
    rec: MessageReceipt, res: MessageResult, *, root: Path | None
) -> MessageReceipt:
    if rec.state == "delivered":
        return rec
    held = res.retryable or res.status == "uncertain"
    state = "delivered" if res.ok else "held" if held else "failed"
    status = res.status if res.status in ("target-gone", "uncertain") else ""
    update = _rcpt.ReceiptUpdate(state=state, detail=res.detail, status=status)
    return _rcpt.update_receipt(rec, update, root=root)


def flush_pointers(
    only: str = "",
    herdr: Runner | None = None,
    hold_paused: tuple[str, ...] = (),
    *,
    urgent: bool = False,
) -> list[PointerResult]:
    """Type owed inbox pointers into idle, empty desks; ``only`` names one queue."""
    runner = make_runner("herdr") if herdr is None else herdr
    results = pointer_retire.retire_gone_workers(runner, only)
    owed = sorted(
        _msg.owed_pointer_desks(only).items(),
        key=lambda pair: wake.pass_order(pair[0]),
    )
    deadline = time.monotonic() + _PASS_WAIT_S
    for queue, desk in owed:
        keep = message_hold.keep_for(queue, desk, hold_paused)
        unread, prompt = wake.queue_pointer_hooks(
            queue, prompt_agent, pointer.typed_nothing, keep
        )
        marks = (lambda q=queue, d=desk: {q: d}, unread, wake.pointer_mark)
        desks = pointer.Desks(
            *marks,
            resolve_herdr_target,
            prompt,
            runner,
            lambda q, ids: wake.prompt_with_watermark(q, ids, lambda: ""),
            wake.forget_notified,
            deadline,
            urgent=urgent,
        )
        with wake.pointer_lock(queue):
            results.extend(message_hold.flush(desks, queue, keep))
    message_ceiling.raise_ceiling_alerts()
    return results
