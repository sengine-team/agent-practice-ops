from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, desk_hook, wake
from agent_ops import message as _msg
from agent_ops import message_receipts as _rcpt
from agent_ops.commands import make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.message_composer import owner_division
from agent_ops.message_idle import deliver_idle, resolve_herdr_target
from agent_ops.message_pointer import (
    Desks,
    composer_known,
    draft_in_composer,
    flush,
    idle_hold,
)
from agent_ops.message_walky import collie_available, collie_runner, who_rows

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.jsontypes import JsonObject
    from agent_ops.message import DeliveryRequest, MessageResult
    from agent_ops.message_pointer import PointerResult
    from agent_ops.message_receipts import DeliveryMode, MessageReceipt


@dataclass(frozen=True)
class SendOptions:
    delivery: str = "idle-only"
    timeout_minutes: int = 0
    receipt_id: str = ""
    now: float | None = None
    root: Path | None = None


@dataclass(frozen=True)
class TrackedResult:
    result: MessageResult
    receipt_id: str
    delivery_mode: str
    receipt_state: str
    timeout_minutes: int
    escalation_state: str

    def as_json(self) -> dict[str, object]:
        return {
            **self.result.as_json(),
            "receipt_id": self.receipt_id,
            "delivery_mode": self.delivery_mode,
            "receipt_state": self.receipt_state,
            "timeout_minutes": self.timeout_minutes,
            "escalation_state": self.escalation_state,
        }


def add_flags(cmd: argparse.ArgumentParser) -> None:
    d_h = "idle-only holds for idle empty composer; force interrupts"
    t_h = "stale-message timeout; 0 uses host.toml or 10"
    _ = cmd.add_argument(
        "--delivery", choices=("idle-only", "force"), default="idle-only", help=d_h
    )
    _ = cmd.add_argument("--timeout-minutes", type=int, default=0, help=t_h)


def cli_options(args: object) -> tuple[str, int]:
    raw, mode = (
        getattr(args, "timeout_minutes", 0),
        getattr(args, "delivery", "idle-only"),
    )
    return (
        mode if isinstance(mode, str) else "idle-only",
        raw if isinstance(raw, int) else 0,
    )


def send(req: DeliveryRequest, options: SendOptions | None = None) -> TrackedResult:
    opts = SendOptions() if options is None else options
    mode: DeliveryMode = "force" if opts.delivery == "force" else "idle-only"
    mins = _rcpt.timeout_minutes(opts.timeout_minutes)
    draft = _rcpt.NewReceipt(req.target, req.subject, req.body, req.kind, mode, mins)
    rec = _rcpt.open_receipt(
        draft, now=opts.now, root=opts.root, receipt_id=opts.receipt_id
    )
    with _rcpt.send_lock(rec.id, opts.root):
        cur = _rcpt.load_receipt(rec.id, root=opts.root) or rec
        if cur.state == "delivered":
            res = _msg.ok_result(
                req, "receipt", "sent", cur.detail or "already delivered"
            )
            st = cur
        else:
            div = owner_division(req.target)
            if div != cur.division:
                cur = _rcpt.update_receipt(
                    cur, _rcpt.ReceiptUpdate(division=div), root=opts.root
                )
            res = _route(req, mode, cur.state == "held")
            st = _store_result(cur, res, root=opts.root)
        return TrackedResult(
            res,
            st.id,
            st.delivery_mode,
            st.state,
            st.timeout_minutes,
            st.escalation_state,
        )


def _retryable(req: DeliveryRequest, detail: str) -> MessageResult:
    return _msg.failure(
        req.target,
        req.kind,
        _msg.FailureSpec(detail, retryable=True, status="retryable"),
    )


def _route(req: DeliveryRequest, mode: DeliveryMode, held: bool) -> MessageResult:
    herdr = make_runner("herdr") if req.herdr is None else req.herdr
    if req.kind == "wake" or _oversee(req, herdr):
        _ = desk_hook.wake(req.target if req.kind == "wake" else "", "message")
        return _msg.deliver(req)
    resolved = resolve_herdr_target(req.target, herdr)
    if mode == "force":
        return _force_prompt(req, resolved, held)
    if resolved is None:
        return _retryable(
            req, f"{req.target} pane could not be resolved; held until it is idle"
        )
    agent, target_herdr, machine = resolved
    if hold := idle_hold(req.target, agent, target_herdr):
        return _retryable(req, hold)
    return deliver_idle(req, target_herdr, resolved) if machine else _msg.deliver(req)


def _oversee(req: DeliveryRequest, herdr: Runner) -> bool:
    collie = collie_runner() if req.collie is None else req.collie
    rows = [] if req.collie is None and not collie_available() else who_rows(collie)
    return _msg.is_oversee_target(req.target.strip(), herdr, rows)


def _force_prompt(
    req: DeliveryRequest, resolved: tuple[JsonObject, Runner, str] | None, held: bool
) -> MessageResult:
    if resolved is None:
        return _msg.failure(
            req.target,
            req.kind,
            _msg.FailureSpec(f"no Herdr agent matched {req.target!r}"),
        )
    agent, herdr, _machine = resolved
    name = _msg.text_field(agent.get("name")) or req.target
    seen = herdr(["agent", "read", name, "--source", "visible"]) if held else None
    if held and (
        seen is None or seen.returncode != 0 or not composer_known(seen.stdout)
    ):
        return _retryable(req, "composer unread")
    if error := prompt_agent(herdr, name, f"{req.subject}\n\n{req.body}"):
        return _msg.failure(req.target, req.kind, _msg.FailureSpec(error))
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0 or draft_in_composer(screen.stdout):
        return _retryable(req, f"{name} still shows the unsent prompt")
    return _msg.ok_result(req, "force-prompt", "sent", f"force-prompted pane {name}")


def _store_result(
    rec: MessageReceipt, res: MessageResult, *, root: Path | None
) -> MessageReceipt:
    if rec.state == "delivered":
        return rec
    state = "delivered" if res.ok else "held" if res.retryable else "failed"
    return _rcpt.update_receipt(
        rec, _rcpt.ReceiptUpdate(state=state, detail=res.detail), root=root
    )


def flush_pointers(only: str = "", herdr: Runner | None = None) -> list[PointerResult]:
    """Type owed inbox pointers into idle, empty desks; ``only`` names one queue."""
    found = briefs.find_division(only, briefs.load_divisions()) if only else None
    runner = make_runner("herdr") if herdr is None else herdr
    marks = (wake.pointer_queues, wake.unread_notices, wake.pointer_mark)
    desks = Desks(*marks, resolve_herdr_target, prompt_agent, runner)
    return flush(desks, found.name if found is not None else only)
