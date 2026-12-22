"""Which queued messages still need attention: unannounced notices and spent reminders."""

from __future__ import annotations

import os
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import handoffs, wake_notified

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.jsontypes import JsonObject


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


def receipt_id(recipient: str, body: str, key: str) -> str:
    """Return a repeatable cross-queue-safe ID for one message intent."""
    identity = key.strip() or body.strip()
    digest = sha256(f"{recipient}\n{identity}".encode()).hexdigest()
    return f"h-message-{digest[:20]}"


def keyed_receipt_id(key: str) -> str:
    """The message receipt ID of a worker message sent with ``key``."""
    return f"m-{sha256(key.encode()).hexdigest()[:16]}"


def _worktree_gone(row: JsonObject) -> bool:
    """True when a merged or reaped record's worktree is provably removed.

    The repository must still resolve and the worktree's parent must be
    readable without it. Any ``OSError``, such as an unmounted disk, a moved
    repository or an unreadable parent, means unknown.
    """
    path, repo = row.get("worktree"), row.get("repo")
    if row.get("status") not in ("merged", "reaped"):
        return False
    if not (isinstance(path, str) and path and isinstance(repo, str) and repo):
        return False
    worktree = Path(path)
    try:
        _ = (Path(repo) / ".git").stat()
        with os.scandir(worktree.parent) as entries:
            return all(entry.name != worktree.name for entry in entries)
    except OSError:
        return False


def spent_reminders(state_dir: Path) -> set[str]:
    """Commit reminders for dispatches that have nothing left to commit.

    Holds the message receipt ID ``clean`` writes now and the ID of the inbox
    handoff older versions queued.
    """
    return {
        ident
        for row in wake_notified.read_rows(state_dir / "dispatch-worktrees.json")
        if isinstance(did := row.get("dispatch_id"), str) and _worktree_gone(row)
        for ident in (
            keyed_receipt_id(f"clean:{did}"),
            receipt_id(f"dispatch:{did}", "", f"clean:{did}"),
        )
    }
