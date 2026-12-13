from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops import message_delivery, message_pointer, message_stale
from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.message import DeliveryRequest, MessageKind, MessageResult

_REGISTERED = message_stale.check_stale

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
        return message_stale.cli_check(json_out=args.json_out)
    kinds: dict[str, MessageKind] = {"followup": "followup", "wake": "wake"}
    kind = kinds.get(args.kind or "auto", "auto")
    text = _resolve_body(args.body, args.words)
    delivery, timeout = message_delivery.cli_options(args)
    usage = (
        "timeout-minutes must be at least 1"
        if timeout < 0
        else _usage_error(args.subject, text)
    )
    if usage:
        return _emit_usage(args.target, kind, usage, json_out=args.json_out)
    req = DeliveryRequest(args.target, args.subject, text, kind=kind)
    sent = message_delivery.send(req, message_delivery.SendOptions(delivery, timeout))
    if not args.json_out:
        return _emit_result(sent.result, json_out=False)
    _out(json.dumps(sent.as_json(), separators=(",", ":")))
    return sent.result.exit_code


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


def _emit_usage(target: str, kind: str, detail: str, *, json_out: bool) -> int:
    res = MessageResult(False, target, kind, "", "usage", False, detail, exit_code=2)
    _ = _emit_result(res, json_out=json_out)
    if not json_out:
        _err(detail)
    return 2


def _emit_result(res: MessageResult, *, json_out: bool) -> int:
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
        return 0
    _err(res.detail)
    return res.exit_code


def handoff(run: Callable[..., int], args: argparse.Namespace, moment: float) -> int:
    """Run a handoff command; after ``deliver``, type owed inbox pointers."""
    code = run(args, moment)
    if getattr(args, "handoff_command", "") == "deliver":
        for result in message_delivery.flush_pointers(str(args.division)):
            _out(f"  {message_pointer.summary(result)}")
    return code
