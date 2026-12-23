from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import briefs, wake
from agent_ops import message_receipts as receipts
from agent_ops.brief_records import BriefInput
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.message import DeliveryRequest, MessageKind
from agent_ops.message_composer import owner_division
from agent_ops.message_delivery import SendOptions, send
from agent_ops.pointer_retire import open_receipts
from agent_ops.wake import WakeOptions

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.message_receipts import MessageReceipt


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
    listed = open_receipts(root, expire=escalate)
    for receipt in listed:
        try:
            cur, retried_now = receipt, False
            if escalate and receipts.undelivered(cur):
                cur, retried_now = _retry(cur, now=moment, root=root)
                retried += int(retried_now)
            cur = receipts.load_receipt(cur.id, root=root) or cur
            if not receipts.stale(cur, moment):
                continue
            findings.append(finding(cur))
            if escalate:
                cur, step = _escalate(cur, now=moment, root=root, retried=retried_now)
                escalated += int(step)
        except (OSError, UnicodeError, ValueError, TypeError, RuntimeError):
            errors.append(finding(receipt))
    return StaleCheck(len(listed), retried, escalated, tuple(findings), tuple(errors))


def deliver_held(scope: str, now: float) -> int:
    scope = scope.casefold()
    failed = False
    for rec in open_receipts(None, expire=True):
        if rec.state != "held" or rec.delivery_mode != "idle-only":
            continue
        if scope and rec.division.casefold() != scope:
            continue
        try:
            current, _ = _retry(rec, now=now, root=None, manual=True)
        except OSError as exc:
            _err(f"message: {rec.id}: {exc}")
            failed = True
            continue
        if current.state in {"delivered", "expired"}:
            _out(finding(current))
        elif current.state == "failed":
            _err(f"message: failed {rec.id} — {rec.target}: {current.detail}")
            failed = True
    return int(failed)


def _retry(
    rec: MessageReceipt, *, now: float, root: Path | None, manual: bool = False
) -> tuple[MessageReceipt, bool]:
    if manual and receipts.stale(rec, now):
        with receipts.send_lock(rec.id, root):
            live = receipts.load_receipt(rec.id, root=root) or rec
            if live.state == "held":
                update = receipts.ReceiptUpdate(
                    state="expired", detail="delivery timeout elapsed"
                )
                live = receipts.update_receipt(live, update, root=root)
            return live, False
    # "" is no notice's text or ID, so it allows nothing beside sent messages.
    hold = () if manual else ("",)
    req = DeliveryRequest(
        rec.target,
        rec.subject,
        rec.body,
        kind=_kind(rec.kind),
        priority=rec.priority,
        hold=hold,
    )
    opts = SendOptions(
        rec.delivery_mode, rec.timeout_minutes, rec.id, now, root, manual
    )
    _ = send(req, opts)
    return receipts.load_receipt(rec.id, root=root) or rec, True


def _escalate(
    rec: MessageReceipt, *, now: float, root: Path | None, retried: bool
) -> tuple[MessageReceipt, bool]:
    live = receipts.load_receipt(rec.id, root=root) or rec
    if not receipts.undelivered(live):
        return live, False
    if live.escalation_state == "none" and not retried:
        _ = _retry(live, now=now, root=root)
    with receipts.send_lock(live.id, root):
        locked = receipts.load_receipt(live.id, root=root) or live
        if not receipts.undelivered(locked):
            return locked, False
        if locked.escalation_state == "none":
            upd = receipts.ReceiptUpdate(escalation_state="retried")
            return receipts.update_receipt(locked, upd, root=root), True
        return _advance(locked, root)


def _advance(rec: MessageReceipt, root: Path | None) -> tuple[MessageReceipt, bool]:
    if rec.escalation_state == "retried":
        div = owner_division(rec.target)
        live = receipts.load_receipt(rec.id, root=root) or rec
        if not receipts.undelivered(live):
            return live, False
        msg = BriefInput(
            div, "Stale message still undelivered", finding(live), severity="blocker"
        )
        brief = briefs.add_brief(msg, state_dir=root, reuse_open=True)
        detail = f"{live.detail}; leader brief {brief.id}".strip("; ")
        upd = receipts.ReceiptUpdate(
            escalation_state="leader", division=div, detail=detail
        )
        return receipts.update_receipt(live, upd, root=root), True
    if rec.escalation_state == "leader":
        opts = WakeOptions(
            key=f"stale-message:{rec.id}", state_dir=root, priority=rec.priority
        )
        queued = wake.wake_agent("oversee", finding(rec), division="oversee", opts=opts)
        note = queued.detail or queued.outcome
        if queued.outcome != "queued":
            note = f"wake {queued.outcome}: {note}; leader brief carries it"
        detail = f"{rec.detail}; oversee {note}"
        return receipts.update_receipt(
            rec,
            receipts.ReceiptUpdate("expired", "owner", detail),
            root=root,
        ), True
    return rec, False


def _scan_errors(root: Path | None) -> tuple[str, ...]:
    return tuple(
        f"message: unreadable receipt {path.name}"
        for path in sorted(receipts.receipts_dir(root).glob("*.json"))
        if receipts.load_receipt(path.stem, root=root) is None
    )


def finding(receipt: MessageReceipt) -> str:
    age = "stale" if receipts.undelivered(receipt) else receipt.state
    prio = f" [{receipt.priority.upper()}]" if receipt.priority != "normal" else ""
    return (
        f"message: {age} [{receipt.division}]{prio} {receipt.id} — "
        f"{receipt.target} {receipt.subject}"
    )


def _kind(value: str) -> MessageKind:
    return "followup" if value == "followup" else "wake" if value == "wake" else "auto"


wake.register_stale_check(check_stale)
