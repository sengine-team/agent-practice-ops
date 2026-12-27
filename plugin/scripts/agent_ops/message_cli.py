from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Protocol

from agent_ops import (
    briefs,
    message_delivery,
    message_receipt_parse,
    message_stale,
    wake,
)
from agent_ops import message_receipts as receipts
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.message import (
    LIMIT_NOTE,
    PRIORITIES,
    DeliveryRequest,
    MessageKind,
    MessageResult,
    is_oversee_name,
    normalize_priority,
)

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace
    from collections.abc import Callable, Sequence


class MessageArgs(Protocol):
    target: str
    subject: str
    body: str
    words: list[str]
    kind: str | None
    json_out: bool


_KINDS: tuple[MessageKind, ...] = ("auto", "followup", "wake")


def configure_parser(cmd: ArgumentParser) -> None:
    _ = cmd.add_argument("target", help="oversee, worker, peer, pane id, or address")
    _ = cmd.add_argument("words", nargs="*", help="optional body words")
    _ = cmd.add_argument("--subject", default="", help="4 to 6 words, max 48 chars")
    _ = cmd.add_argument("--body", default="", help="message body")
    _ = cmd.add_argument(
        "--kind",
        choices=(*_KINDS, "info"),
        default="auto",
        help="info records a passive brief for oversee",
    )
    prio = cmd.add_mutually_exclusive_group()
    _ = prio.add_argument(
        "--priority", choices=PRIORITIES, default="", help="urgent|high|normal|low"
    )
    _ = prio.add_argument(
        "--urgent", action="store_true", help="shorthand for --priority urgent"
    )
    message_delivery.add_flags(cmd)
    _ = cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit JSON"
    )


def cmd_message(
    args: MessageArgs, *, on_oversee: Callable[[], None] | None = None
) -> int:
    if args.target.strip() == "check-stale":
        return _check_stale(json_out=args.json_out)
    kinds: dict[str, MessageKind] = {"followup": "followup", "wake": "wake"}
    kind = kinds.get(args.kind or "auto", "auto")
    text = _resolve_body(args.body, args.words)
    timeout = raw if isinstance(raw := getattr(args, "timeout_minutes", 0), int) else 0
    delivery = "force" if getattr(args, "delivery", "") == "force" else "idle-only"
    usage = (
        "timeout-minutes must be at least 1"
        if timeout < 0
        else _usage_error(args.subject, text)
    )
    if usage:
        res = MessageResult(
            False,
            args.target,
            args.kind or kind,
            "",
            "usage",
            False,
            usage,
            exit_code=2,
        )
        return _emit_result(res, json_out=args.json_out)
    priority = (
        "urgent"
        if getattr(args, "urgent", False)
        else normalize_priority(getattr(args, "priority", ""))
    )
    if args.kind == "info":
        return _record_info(args, text, priority, delivery, timeout)
    req = DeliveryRequest(args.target, args.subject, text, kind=kind, priority=priority)
    sent = message_delivery.send(req, message_delivery.SendOptions(delivery, timeout))
    if sent.result.ok and sent.result.refused_walkytalky and on_oversee is not None:
        on_oversee()
    if not args.json_out:
        return _emit_result(sent.result)
    _out(json.dumps(sent.as_json(), separators=(",", ":")))
    return sent.result.exit_code


def _record_info(
    args: MessageArgs, text: str, priority: str, delivery: str, timeout: int
) -> int:
    if (
        not is_oversee_name(args.target)
        or delivery == "force"
        or priority != "normal"
        or timeout
    ):
        detail = "info requires an oversee name with normal priority and no delivery overrides"
        result = MessageResult(
            False, args.target, "info", "", "usage", False, detail, exit_code=2
        )
    else:
        brief = briefs.add_brief(
            briefs.BriefInput("oversee", args.subject, text, "info"), reuse_open=True
        )
        result = MessageResult(
            True, args.target, "info", "brief", "recorded", False, "", brief_id=brief.id
        )
    return _emit_result(result, json_out=args.json_out)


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


def _emit_result(res: MessageResult, *, json_out: bool = False) -> int:
    if json_out:
        _out(json.dumps(res.as_json(), separators=(",", ":")))
        return res.exit_code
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
        if LIMIT_NOTE in res.detail:
            _out(LIMIT_NOTE)
        return 0
    (_out, _err)[bool(res.exit_code)](res.detail)
    return res.exit_code


type Notify = Callable[[Namespace, float], tuple[str, int]]


def handoff(
    run: Callable[..., int], args: Namespace, now: float, notify: Notify
) -> int:
    code = run(args, now)
    cmd = getattr(args, "handoff_command", "")
    if cmd != "deliver" and (cmd != "add" or code):
        return code
    try:
        division, status = notify(args, now)
        if status or cmd != "deliver" or args.skip_messages:
            return status or code
        return message_stale.deliver_held(division, now) or code
    except OSError as exc:
        _err(str(exc))
        return 1


wake.register_worker_sender(message_receipt_parse.send_worker)
