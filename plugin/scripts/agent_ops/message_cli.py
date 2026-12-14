from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    handoffs,
    handoffs_orders,
    inbox_cutover,
    message_delivery,
    message_oversee_pointer,
    message_pointer,
    message_stale,
)
from agent_ops import message_receipts as receipts
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.handoff_identity import canonical_division
from agent_ops.handoff_migration import MigrationError
from agent_ops.message import DeliveryRequest, MessageKind, MessageResult

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence


class MessageArgs(Protocol):
    target: str
    subject: str
    body: str
    words: list[str]
    kind: str | None
    json_out: bool


_KINDS: tuple[MessageKind, ...] = ("auto", "followup", "wake")


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    _ = cmd.add_argument("target", help="oversee, worker, peer, pane id, or address")
    _ = cmd.add_argument("words", nargs="*", help="optional body words")
    _ = cmd.add_argument("--subject", default="", help="4 to 6 words, max 48 chars")
    _ = cmd.add_argument("--body", default="", help="message body")
    _ = cmd.add_argument(
        "--kind", choices=_KINDS, default="auto", help="auto|followup|wake"
    )
    message_delivery.add_flags(cmd)
    _ = cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit JSON"
    )


def cmd_message(args: MessageArgs) -> int:
    if args.target.strip() == "check-stale":
        return _check_stale(json_out=args.json_out)
    kinds: dict[str, MessageKind] = {"followup": "followup", "wake": "wake"}
    kind = kinds.get(args.kind or "auto", "auto")
    text = _resolve_body(args.body, args.words)
    timeout_arg = getattr(args, "timeout_minutes", 0)
    timeout = timeout_arg if isinstance(timeout_arg, int) else 0
    delivery = "force" if getattr(args, "delivery", "") == "force" else "idle-only"
    usage = (
        "timeout-minutes must be at least 1"
        if timeout < 0
        else _usage_error(args.subject, text)
    )
    if usage:
        if args.json_out:
            res = MessageResult(
                False, args.target, kind, "", "usage", False, usage, exit_code=2
            )
            _out(json.dumps(res.as_json(), separators=(",", ":")))
        else:
            _err(usage)
        return 2
    req = DeliveryRequest(args.target, args.subject, text, kind=kind)
    sent = message_delivery.send(req, message_delivery.SendOptions(delivery, timeout))
    if not args.json_out:
        return _emit_result(sent.result)
    _out(json.dumps(sent.as_json(), separators=(",", ":")))
    return sent.result.exit_code


def _check_stale(*, json_out: bool) -> int:
    scan = message_stale.check_stale()
    left = [
        message_stale.finding(rec)
        for rec in receipts.list_receipts()
        if receipts.stale(rec, time.time())
    ]
    shown = (*left, *scan.errors)
    if json_out:
        payload = {**asdict(scan), "ok": not shown, "findings": left}
        _out(json.dumps(payload, separators=(",", ":")))
    elif shown:
        for line in shown:
            _err(line)
    else:
        _out(f"checked {scan.checked} receipts; none stale")
    return int(bool(shown))


def _usage_error(subject: str, body: str) -> str:
    if not (4 <= len(subject.split()) <= 6):
        return "subject must be 4 to 6 words"
    if len(subject) > 48:
        return "subject must be at most 48 characters"
    return "" if body.strip() else "message body is required"


def _resolve_body(body: str, words: Sequence[str]) -> str:
    if body:
        return body
    if words:
        return " ".join(words)
    return "" if sys.stdin.isatty() else sys.stdin.read()


def _emit_result(res: MessageResult) -> int:
    if res.ok:
        bits = (
            res.status,
            res.route,
            res.target,
            res.address,
            res.wake_id,
            res.brief_id,
        )
        _out(" ".join(p for p in bits if p))
        return 0
    _err(res.detail)
    return res.exit_code


def handoff(run: Callable[..., int], args: argparse.Namespace, moment: float) -> int:
    code = run(args, moment)
    if getattr(args, "handoff_command", "") != "deliver":
        return code
    try:
        division = canonical_division(str(args.division))
        unread = handoffs_orders.pending_inbox(
            handoffs.list_handoffs(division, inbox=True), moment
        )
        _out(f"Inbox queued: {len(unread)} eligible unread notice(s).")
        results = message_delivery.flush_pointers(division)
        if not division or division == inbox_cutover.OVERSEE:
            results += message_oversee_pointer.flush(moment)
        _out(f"Pane notified: {sum(result.typed for result in results)} pointer(s).")
        for result in results:
            _out(f"  {message_pointer.summary(result)}")
        if args.skip_messages:
            return code
        messages = message_stale.deliver_held(division, moment)
        return code or messages
    except (MigrationError, OSError) as exc:
        _err(str(exc))
        return 1
