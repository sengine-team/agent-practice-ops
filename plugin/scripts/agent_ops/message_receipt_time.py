"""When a message was delivered: set once, and optional in stored receipts."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_ops.message_receipts import MessageReceipt


def settle(new: MessageReceipt, live: MessageReceipt | None) -> MessageReceipt:
    """Keep a delivered receipt delivered at its first time, or time a new delivery."""
    if live is not None and live.state == "delivered":
        return replace(new, state="delivered", delivered_at=live.delivered_at)
    return replace(new, delivered_at=time.time()) if new.state == "delivered" else new


def stored_time(raw: object) -> float:
    """The stored time, or 0 for a receipt written before the field existed."""
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return 0.0
    return float(raw)
