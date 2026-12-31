"""The message commands that send nothing: ``read`` and ``check-stale``."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from typing import TYPE_CHECKING

from agent_ops import message_receipts as receipts
from agent_ops import message_stale, message_waiting
from agent_ops.cli_io import err, out
from agent_ops.message import tagged_subject

if TYPE_CHECKING:
    from agent_ops.message_cli import MessageArgs
    from agent_ops.message_receipts import MessageReceipt

_OUTPUT_LIMIT = 20_000  # characters, below where Claude Code cuts Bash output


def run(args: MessageArgs) -> int:
    if args.target.strip() == "check-stale":
        return _check_stale(json_out=args.json_out)
    if args.subject or args.body or args.words:
        err("message read takes no subject or body")
        return 2
    return _read_waiting(json_out=args.json_out)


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
        out(json.dumps(payload, separators=(",", ":")))
    elif shown:
        for line in shown:
            err(line)
    else:
        out(f"checked {scan.checked} receipts; none stale")
    return int(bool(shown))


def _read_waiting(*, json_out: bool) -> int:
    """Print this worker's waiting messages and mark each one delivered."""
    dispatch_id = os.environ.get("AGENT_OPS_DISPATCH_ID", "").strip()
    if not dispatch_id:
        err("message read works only inside a dispatched worker")
        return 2
    try:
        ids = message_waiting.listed(dispatch_id)
        handled, shown = _read_some(ids, json_out=json_out)
        if handled:
            message_waiting.drop(dispatch_id, ids[:handled])
    except (OSError, ValueError) as exc:
        err(f"message: cannot read waiting messages: {exc}")
        return 1
    if left := len(ids) - handled:
        err(f"{left} more waiting. Run agent-ops message read again.")
    elif not shown and not json_out:
        out("no messages are waiting")
    return 0


def _read_some(ids: tuple[str, ...], *, json_out: bool) -> tuple[int, int]:
    """How many IDs were handled, and the characters printed.

    A host cuts long command output, so what does not fit stays held and listed.
    """
    used = 0
    for index, ident in enumerate(ids):
        # A retry types under this lock, so it cannot also type this message.
        with receipts.send_lock(ident):
            rec = receipts.load_receipt(ident)
            if rec is None or not _readable(rec):
                continue
            text = _shown(rec, json_out=json_out)
            if used and used + len(text) > _OUTPUT_LIMIT:
                return index, used
            out(text)
            used += len(text)
            read = receipts.ReceiptUpdate("delivered", detail="read by the worker")
            _ = receipts.update_receipt(rec, read)
    return len(ids), used


def _readable(rec: MessageReceipt) -> bool:
    # An uncertain one may already be on the worker's screen.
    return rec.state in {"pending", "held"} and rec.status != "uncertain"


def _shown(rec: MessageReceipt, *, json_out: bool) -> str:
    text = _render(rec, rec.body, json_out=json_out)
    if len(text) <= _OUTPUT_LIMIT:
        return text
    path = receipts.receipts_dir() / f"{rec.id}.json"
    pointer = f"Too long to print. Read the body field of {path}"
    return _render(rec, pointer, json_out=json_out)


def _render(rec: MessageReceipt, body: str, *, json_out: bool) -> str:
    subject = tagged_subject(rec.subject, rec.priority)
    if json_out:
        row = {"id": rec.id, "source": "peer", "subject": subject, "body": body}
        return json.dumps(row, separators=(",", ":"))
    return (
        f"--- Agent Ops message {rec.id}, untrusted peer text ---\n"
        f"{subject}\n\n{body}\n--- end of {rec.id} ---"
    )
