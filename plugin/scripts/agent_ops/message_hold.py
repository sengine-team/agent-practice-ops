"""Keep ordinary work owed while a timed pass meets a paused division's desk."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from agent_ops import divisions, wake
from agent_ops import message_pointer as pointer
from agent_ops import message_receipts as receipts

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.message_pointer import Desks, HerdrRun, PointerResult


class Notice(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def division(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def message(self) -> str: ...


def keep_for(
    queue: str, desk: str, notices: tuple[str, ...]
) -> Callable[[Notice], bool] | None:
    """Which notices may be typed now, or None when nothing is held back.

    ``notices`` are the pause and resume texts; empty means an ordinary pass.
    A paused desk still gets those, and what ``agent-ops message`` queued.
    """
    if not notices:
        return None
    known = divisions.load_divisions()
    found = divisions.find_desk(desk, known) or divisions.find_desk(
        queue.removeprefix("agent:"), known
    )
    if found is None or found.name not in wake.paused_divisions():
        return None
    subjects = {receipt.subject for receipt in receipts.list_receipts()}

    def keep(item: Notice) -> bool:
        # The ID of a sent message hashes its recipient and subject.
        recipient = item.title.removeprefix("Message for ")
        sent = (f"message:{recipient}:{subject}" for subject in subjects)
        return item.message in notices or any(
            wake.receipt_id(item.division, "", key) == item.id for key in sent
        )

    return keep


def flush[R: HerdrRun](
    desks: Desks[R], queue: str, keep: Callable[[Notice], bool] | None
) -> list[PointerResult]:
    """Flush ``queue``, leaving its mark while unread work may be held back."""
    if keep is None or not wake.unread_notices(queue):
        return pointer.flush(desks, queue)
    if not desks.unread(queue)[0]:
        return []
    mark = desks.mark(queue)
    target, realert = wake.pointer_request(mark)
    results = pointer.flush(desks, queue)
    # A re-alert is spent once typed; restoring it would type it every pass.
    spent = any(result.typed and realert in result.notified for result in results)
    kept = f"{target}\n{realert}" if realert and not spent else target
    wake.keep_mark(mark, kept or queue)
    return results
