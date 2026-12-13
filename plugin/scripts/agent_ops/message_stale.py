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
    retried = escalated = 0
    findings: list[str] = []
    errors = list(_scan_errors(root))
    receipts = list_receipts(root=root)
    for receipt in receipts:
        try:
            cur, retried_now = receipt, False
            if escalate and cur.state in {"pending", "held", "failed"}:
                cur, retried_now = _retry(cur, now=moment, root=root)
                retried += int(retried_now)
            cur = load_receipt(cur.id, root=root) or cur
            if not stale(cur, moment):
                continue
            findings.append(_finding(cur))
            if escalate:
                cur, step = _escalate(cur, now=moment, root=root, retried=retried_now)
                escalated += int(step)
        except (OSError, UnicodeError, ValueError, TypeError, RuntimeError):
            errors.append(_finding(receipt))
    return StaleCheck(len(receipts), retried, escalated, tuple(findings), tuple(errors))


def cli_check(*, json_out: bool) -> int:
    res = check_stale()
    left = tuple(_finding(i) for i in list_receipts() if stale(i, time.time()))
    shown = (*left, *res.errors)
    if json_out:
        payload = {
            "ok": not shown,
            "checked": res.checked,
            "retried": res.retried,
            "escalated": res.escalated,
            "findings": list(left),
            "errors": list(res.errors),
        }
        _out(json.dumps(payload, separators=(",", ":")))
        return 0 if not shown else 1
    if shown:
        for line in shown:
            _err(line)
        return 1
    _out(f"checked {res.checked} receipts; none stale")
    return 0


def _retry(
    rec: MessageReceipt, *, now: float, root: Path | None
) -> tuple[MessageReceipt, bool]:
    req = DeliveryRequest(rec.target, rec.subject, rec.body, kind=_kind(rec.kind))
    opts = SendOptions(rec.delivery_mode, rec.timeout_minutes, rec.id, now, root)
    _ = send(req, opts)
    return load_receipt(rec.id, root=root) or rec, True


def _escalate(
    rec: MessageReceipt, *, now: float, root: Path | None, retried: bool
) -> tuple[MessageReceipt, bool]:
    live = load_receipt(rec.id, root=root) or rec
    if live.state == "delivered":
        return live, False
    if live.escalation_state == "none" and not retried:
        _ = _retry(live, now=now, root=root)
    with send_lock(live.id, root):
        locked = load_receipt(live.id, root=root) or live
        if locked.state == "delivered":
            return locked, False
        if locked.escalation_state == "none":
            upd = ReceiptUpdate(escalation_state="retried")
            return update_receipt(locked, upd, root=root), True
        return _advance(locked, root)


def _advance(rec: MessageReceipt, root: Path | None) -> tuple[MessageReceipt, bool]:
    if rec.escalation_state == "retried":
        div = owner_division(rec.target)
        live = load_receipt(rec.id, root=root) or rec
        if live.state == "delivered":
            return live, False
        msg = BriefInput(
            div, "Stale message still undelivered", _finding(live), severity="blocker"
        )
        brief = briefs.add_brief(msg, state_dir=root, reuse_open=True)
        detail = f"{live.detail}; leader brief {brief.id}".strip("; ")
        upd = ReceiptUpdate(escalation_state="leader", division=div, detail=detail)
        return update_receipt(live, upd, root=root), True
    if rec.escalation_state == "leader":
        opts = WakeOptions(key=f"stale-message:{rec.id}", state_dir=root)
        queued = wake.wake_agent(
            "oversee", _finding(rec), division="oversee", opts=opts
        )
        if queued.outcome != "queued":
            return rec, False
        detail = f"{rec.detail}; oversee {queued.detail or queued.outcome}"
        return update_receipt(
            rec, ReceiptUpdate(escalation_state="owner", detail=detail), root=root
        ), True
    return rec, False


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
