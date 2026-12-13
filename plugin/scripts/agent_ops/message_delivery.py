from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.herdr_launch import prompt_agent
from agent_ops.message import (
    DeliveryRequest,
    FailureSpec,
    MessageResult,
    deliver,
    failure,
    is_oversee_target,
    ok_result,
    text_field,
)
from agent_ops.message_composer import composer_known, draft_in_composer, owner_division
from agent_ops.message_idle import resolve_herdr_agent
from agent_ops.message_receipts import (
    DeliveryMode,
    MessageReceipt,
    NewReceipt,
    ReceiptUpdate,
    load_receipt,
    open_receipt,
    send_lock,
    timeout_minutes,
    update_receipt,
)
from agent_ops.message_walky import collie_available, collie_runner, who_rows

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from agent_ops.commands import Runner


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
    d_help = "idle-only holds for idle empty composer; force interrupts"
    t_help = "stale-message timeout; 0 uses host.toml or 10"
    _ = cmd.add_argument(
        "--delivery", choices=("idle-only", "force"), default="idle-only", help=d_help
    )
    _ = cmd.add_argument("--timeout-minutes", type=int, default=0, help=t_help)


def cli_options(args: object) -> tuple[str, int]:
    raw = getattr(args, "timeout_minutes", 0)
    mode = getattr(args, "delivery", "idle-only")
    return (
        mode if isinstance(mode, str) else "idle-only",
        raw if isinstance(raw, int) else 0,
    )


def send(request: DeliveryRequest, options: SendOptions | None = None) -> TrackedResult:
    opts = SendOptions() if options is None else options
    mode: DeliveryMode = "force" if opts.delivery == "force" else "idle-only"
    minutes = timeout_minutes(opts.timeout_minutes)
    draft = NewReceipt(
        request.target, request.subject, request.body, request.kind, mode, minutes
    )
    receipt = open_receipt(
        draft, now=opts.now, root=opts.root, receipt_id=opts.receipt_id
    )
    with send_lock(receipt.id, opts.root):
        current = load_receipt(receipt.id, root=opts.root) or receipt
        if current.state == "delivered":
            result = ok_result(
                request, "receipt", "sent", current.detail or "already delivered"
            )
            stored = current
        else:
            division = owner_division(request.target)
            if division != current.division:
                current = update_receipt(
                    current, ReceiptUpdate(division=division), root=opts.root
                )
            result = _route(request, mode, current.state == "held")
            stored = _store_result(current, result, root=opts.root)
        return TrackedResult(
            result,
            stored.id,
            stored.delivery_mode,
            stored.state,
            stored.timeout_minutes,
            stored.escalation_state,
        )


def _retryable(request: DeliveryRequest, detail: str) -> MessageResult:
    return failure(
        request.target,
        request.kind,
        FailureSpec(detail, retryable=True, status="retryable"),
    )


def _route(request: DeliveryRequest, mode: DeliveryMode, held: bool) -> MessageResult:
    herdr = make_runner("herdr") if request.herdr is None else request.herdr
    if request.kind == "wake" or _oversee(request, herdr):
        return deliver(request)
    hold = _idle_hold(request, herdr) if mode == "idle-only" else ""
    if hold:
        return _retryable(request, hold)
    return _force_prompt(request, herdr, held) if mode == "force" else deliver(request)


def _oversee(request: DeliveryRequest, herdr: Runner) -> bool:
    collie = collie_runner() if request.collie is None else request.collie
    rows = [] if request.collie is None and not collie_available() else who_rows(collie)
    return is_oversee_target(request.target.strip(), herdr, rows)


def _idle_hold(request: DeliveryRequest, herdr: Runner) -> str:
    agent = resolve_herdr_agent(request.target, herdr)
    if agent is None:
        return f"{request.target} pane could not be resolved; held until it is idle"
    status = text_field(agent.get("agent_status")).lower() or "unknown"
    name = text_field(agent.get("name")) or request.target
    if status not in {"idle", "done"}:
        return f"{name} is {status}; held until the pane is idle"
    if agent.get("focused") is True:
        return f"{name} is focused; held until the composer is idle"
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0:
        return f"{name} composer could not be read; held until it is empty"
    if draft_in_composer(screen.stdout):
        return f"{name} has a draft in the composer; held until it is empty"
    return ""


def _force_prompt(request: DeliveryRequest, herdr: Runner, held: bool) -> MessageResult:
    agent = resolve_herdr_agent(request.target, herdr)
    if agent is None:
        return failure(
            request.target,
            request.kind,
            FailureSpec(f"no Herdr agent matched {request.target!r}"),
        )
    name = text_field(agent.get("name")) or request.target
    seen = herdr(["agent", "read", name, "--source", "visible"]) if held else None
    if held and (
        seen is None or seen.returncode != 0 or not composer_known(seen.stdout)
    ):
        return _retryable(request, "composer unread")
    error = prompt_agent(herdr, name, f"{request.subject}\n\n{request.body}")
    if error:
        return failure(request.target, request.kind, FailureSpec(error))
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0 or draft_in_composer(screen.stdout):
        return _retryable(request, f"{name} still shows the unsent prompt")
    return ok_result(request, "force-prompt", "sent", f"force-prompted pane {name}")


def _store_result(
    receipt: MessageReceipt, result: MessageResult, *, root: Path | None
) -> MessageReceipt:
    if receipt.state == "delivered":
        return receipt
    state = "delivered" if result.ok else "held" if result.retryable else "failed"
    return update_receipt(
        receipt, ReceiptUpdate(state=state, detail=result.detail), root=root
    )
