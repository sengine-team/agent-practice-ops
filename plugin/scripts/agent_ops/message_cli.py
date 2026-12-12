from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Protocol

from agent_ops.cli_io import err as _err
from agent_ops.cli_io import out as _out
from agent_ops.message import DeliveryRequest, MessageKind, MessageResult, deliver

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence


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
    _ = cmd.add_argument(
        "--subject", required=True, help="4 to 6 words, at most 48 characters"
    )
    _ = cmd.add_argument("--body", default="", help="message body")
    kind_help = "auto, followup, or wake (default: auto)"
    _ = cmd.add_argument("--kind", choices=_KINDS, default="auto", help=kind_help)
    _ = cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit one JSON object"
    )


def cmd_message(args: MessageArgs) -> int:
    kind = args.kind or "auto"
    kinds: dict[str, MessageKind] = {"followup": "followup", "wake": "wake"}
    resolved_kind = kinds.get(kind, "auto")
    text = _resolve_body(args.body, args.words)
    usage = _usage_error(args.subject, text)
    if usage:
        return _emit_usage(args.target, resolved_kind, usage, json_out=args.json_out)
    request = DeliveryRequest(args.target, args.subject, text, kind=resolved_kind)
    return _emit_result(deliver(request), json_out=args.json_out)


def _usage_error(subject: str, body: str) -> str:
    words = subject.split()
    if not (4 <= len(words) <= 6):
        return "subject must be 4 to 6 words"
    if len(subject) > 48:
        return "subject must be at most 48 characters"
    if not body.strip():
        return "message body is required"
    return ""


def _resolve_body(body: str, words: Sequence[str]) -> str:
    if body:
        return body
    if words:
        return " ".join(words)
    if sys.stdin.isatty():
        return ""
    return sys.stdin.read()


def _emit_usage(target: str, kind: str, detail: str, *, json_out: bool) -> int:
    result = MessageResult(False, target, kind, "", "usage", False, detail, exit_code=2)
    _ = _emit_result(result, json_out=json_out)
    if not json_out:
        _err(detail)
    return 2


def _emit_result(result: MessageResult, *, json_out: bool) -> int:
    if json_out:
        _out(json.dumps(result.as_json(), separators=(",", ":")))
        return result.exit_code
    if result.ok:
        bits = [result.status, result.route, result.target]
        bits += [result.address, result.wake_id, result.brief_id]
        _out(" ".join(part for part in bits if part))
        return 0
    _err(result.detail)
    return result.exit_code


def script_stdout(inner: str) -> str | None:
    from agent_ops.message_idle import shell_groups

    chunks: list[str] = []
    pipe: list[str] = []
    known = False
    for group, sep in shell_groups(inner):
        pipe.append(group)
        if sep == "|":
            continue
        text = _pipe_stdout(pipe)
        pipe = []
        if text is None:
            continue
        known = True
        if text:
            chunks.append(text)
    return " ".join(chunks) if known else None


def _pipe_stdout(groups: Sequence[str]) -> str | None:
    last = _group_stdout(groups[-1]) if groups else None
    if last or len(groups) < 2:
        return last
    prev = _group_stdout(groups[-2])
    return prev if last == "" else last


def _group_stdout(group: str) -> str | None:
    import shlex
    from pathlib import Path

    from agent_ops.message import lookup_word
    from agent_ops.message_idle import nested_script
    from agent_ops.message_shell import ready_command

    try:
        words = shlex.split(group)
    except ValueError:
        words = group.split()
    found = lookup_word(words)
    if found is not None:
        return found
    probe = ready_command(words)
    found = lookup_word(probe)
    if found is not None:
        return found
    if not probe:
        return None
    nested = nested_script(Path(probe[0]).name, probe[1:])
    if nested:
        return script_stdout(nested)
    return _printed_out(probe)


def _printed_out(probe: Sequence[str]) -> str | None:
    from pathlib import Path

    from agent_ops.message_shell import printed_script

    name = Path(probe[0]).name
    if name in {"cat", "tee"}:
        return printed_script(probe)
    if name == "echo":
        return _echo_text(probe[1:])
    if name == "printf":
        return _printf_text(probe[1:])
    return None


def _echo_text(args: Sequence[str]) -> str:
    words = list(args)
    while words and (
        words[0] in {"-n", "-e", "-E", "--"}
        or (words[0].startswith("-") and set(words[0][1:]) <= {"n", "e", "E"})
    ):
        words.pop(0)
    return " ".join(words)


def _printf_text(args: Sequence[str]) -> str:
    if not args:
        return ""
    fmt = args[0].replace("\\n", "\n")
    if "%s" not in fmt:
        return fmt
    out = fmt
    for value in args[1:]:
        out = out.replace("%s", value, 1)
    return out.replace("%s", "")
