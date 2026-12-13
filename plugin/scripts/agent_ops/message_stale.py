from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, wake
from agent_ops.brief_records import BriefInput
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.message import DeliveryRequest, MessageKind
from agent_ops.message_composer import owner_division
from agent_ops.message_delivery import SendOptions, send
from agent_ops.message_receipts import (
    MessageReceipt,
    ReceiptUpdate,
    list_receipts,
    load_receipt,
    receipts_dir,
    send_lock,
    stale,
    undelivered,
    update_receipt,
)
from agent_ops.wake import WakeOptions

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class StaleCheck:
    checked: int
    retried: int
    escalated: int
    findings: tuple[str, ...]
    errors: tuple[str, ...]


def check_stale(
    *, escalate: bool = True, now: float | None = None, root: Path | None = None
) -> StaleCheck:
    moment = time.time() if now is None else now
    retried = 0
    escalated = 0
    findings: list[str] = []
    errors: list[str] = []
    receipts = list_receipts(root=root)
    errors.extend(_scan_errors(root))
    for receipt in receipts:
        try:
            current = receipt
            retried_now = False
            if escalate and current.state in {"pending", "held", "failed"}:
                current, retried_now = _retry(current, now=moment, root=root)
                retried += int(retried_now)
            current = load_receipt(current.id, root=root) or current
            if not stale(current, moment):
                continue
            findings.append(_finding(current))
            if not escalate:
                continue
            current, step = _escalate(
                current, now=moment, root=root, retried=retried_now
            )
            escalated += int(step)
        except (OSError, UnicodeError, ValueError, TypeError, RuntimeError):
            errors.append(_finding(receipt))
    return StaleCheck(len(receipts), retried, escalated, tuple(findings), tuple(errors))


def cli_check(*, json_out: bool) -> int:
    result = check_stale()
    leftover = tuple(_finding(i) for i in list_receipts() if stale(i, time.time()))
    shown = (*leftover, *result.errors)
    if json_out:
        payload = {
            "ok": not shown,
            "checked": result.checked,
            "retried": result.retried,
            "escalated": result.escalated,
            "findings": list(leftover),
            "errors": list(result.errors),
        }
        _out(json.dumps(payload, separators=(",", ":")))
        return 0 if payload["ok"] else 1
    if shown:
        for line in shown:
            _err(line)
        return 1
    _out(f"checked {result.checked} receipts; none stale")
    return 0


def _retry(
    receipt: MessageReceipt, *, now: float, root: Path | None
) -> tuple[MessageReceipt, bool]:
    request = DeliveryRequest(
        receipt.target, receipt.subject, receipt.body, kind=_kind(receipt.kind)
    )
    opts = SendOptions(
        receipt.delivery_mode, receipt.timeout_minutes, receipt.id, now, root
    )
    _ = send(request, opts)
    return load_receipt(receipt.id, root=root) or receipt, True


def _escalate(
    receipt: MessageReceipt, *, now: float, root: Path | None, retried: bool
) -> tuple[MessageReceipt, bool]:
    live = load_receipt(receipt.id, root=root) or receipt
    if live.state == "delivered":
        return live, False
    if live.escalation_state == "none" and not retried:
        _ = _retry(live, now=now, root=root)
    with send_lock(live.id, root):
        locked = load_receipt(live.id, root=root) or live
        if locked.state == "delivered":
            return locked, False
        if locked.escalation_state == "none":
            change = ReceiptUpdate(escalation_state="retried")
            return update_receipt(locked, change, root=root), True
        return _advance(locked, root)


def _advance(receipt: MessageReceipt, root: Path | None) -> tuple[MessageReceipt, bool]:
    if receipt.escalation_state == "retried":
        division = owner_division(receipt.target)
        live = load_receipt(receipt.id, root=root) or receipt
        if live.state == "delivered":
            return live, False
        msg = BriefInput(
            division,
            "Stale message still undelivered",
            _finding(live),
            severity="blocker",
        )
        brief = briefs.add_brief(msg, state_dir=root, reuse_open=True)
        detail = f"{live.detail}; leader brief {brief.id}".strip("; ")
        change = ReceiptUpdate(
            escalation_state="leader", division=division, detail=detail
        )
        return update_receipt(live, change, root=root), True
    if receipt.escalation_state == "leader":
        opts = WakeOptions(key=f"stale-message:{receipt.id}", state_dir=root)
        queued = wake.wake_agent(
            "oversee", _finding(receipt), division="oversee", opts=opts
        )
        if queued.outcome != "queued":
            return receipt, False
        detail = f"{receipt.detail}; oversee {queued.detail or queued.outcome}"
        change = ReceiptUpdate(escalation_state="owner", detail=detail)
        return update_receipt(receipt, change, root=root), True
    return receipt, False


def _scan_errors(root: Path | None) -> tuple[str, ...]:
    folder = receipts_dir(root)
    paths = sorted(folder.glob("*.json")) if folder.is_dir() else []
    return tuple(
        f"message: unreadable receipt {path.name}"
        for path in paths
        if load_receipt(path.stem, root=root) is None
    )


def _finding(receipt: MessageReceipt) -> str:
    age = "stale" if undelivered(receipt) else receipt.state
    return (
        f"message: {age} [{receipt.division}] {receipt.id} — "
        f"{receipt.target} {receipt.subject}"
    )


def _kind(value: str) -> MessageKind:
    return "followup" if value == "followup" else "wake" if value == "wake" else "auto"


wake.register_stale_check(check_stale)
