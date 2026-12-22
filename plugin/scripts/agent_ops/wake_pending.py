"""Wake pending."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import handoffs, wake_notified

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def unannounced_notices(
    queue: str,
    items: Sequence[handoffs.Handoff],
    realert: str,
    state_dir: Path | None = None,
) -> list[handoffs.Handoff]:
    prior = wake_notified.notified_ids(queue, items, state_dir)
    return [item for item in items if item.id not in prior or item.id == realert]


def arm_pointer(
    queue: str,
    target: str,
    items: Sequence[handoffs.Handoff],
    *,
    state_dir: Path | None = None,
    realert: str = "",
) -> bool:
    """Owe a pointer for unannounced unread work or an explicit re-alert."""
    from agent_ops import inbox_delivery

    if not inbox_delivery.pointer_allowed(queue, state_dir):
        return False
    unread = [item for item in items if item.delivered is None and item.done is None]
    mark = wake_notified.pointer_mark(queue, state_dir)
    with wake_notified.pointer_lock(queue, state_dir):
        if not unannounced_notices(queue, unread, realert, state_dir):
            return False
        if realert or not mark.exists():
            wake_notified.write_atomic(
                mark, f"{target}\n{realert}" if realert else target
            )
    return True
