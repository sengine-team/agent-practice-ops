"""List a held follow-up for the busy local Claude worker it is meant for."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from agent_ops import message as _msg
from agent_ops import message_composer as composer
from agent_ops import message_waiting, wake
from agent_ops.commands import make_runner
from agent_ops.divisions import StateReadError

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.message import DeliveryRequest
    from agent_ops.message_receipts import MessageReceipt


def list_waiting(req: DeliveryRequest, rec: MessageReceipt, root: Path | None) -> None:
    """List a held message for its worker's hook, which announces it."""
    if rec.state != "held" or rec.status == "uncertain" or req.kind == "wake":
        return
    try:
        dispatch_id = _local_claude_dispatch(req, root)
        # The worker already has its launch instruction; that receipt only looks held.
        launch = wake.keyed_receipt_id(f"bootstrap:{dispatch_id}")
        if dispatch_id and rec.id != launch:
            message_waiting.add(dispatch_id, rec.id, root)
    except (OSError, ValueError, StateReadError) as exc:  # the send already succeeded
        logging.getLogger(__name__).warning("cannot list %s: %s", rec.id, exc)


def _local_claude_dispatch(req: DeliveryRequest, root: Path | None) -> str:
    herdr = make_runner("herdr") if req.herdr is None else req.herdr
    found = composer.dispatch_target(req.target.strip(), herdr, root)
    if not found:
        return ""
    row, _runner, machine = found
    if machine or row.get("agent_kind") != "claude":
        return ""
    return _msg.text_field(row.get("dispatch_id"))
