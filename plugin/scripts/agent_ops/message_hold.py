"""Keep ordinary work owed while a timed pass meets a paused division's desk."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from agent_ops import divisions, wake
from agent_ops import message_pointer as pointer
from agent_ops import message_receipts as receipts

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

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

    ``notices`` are the texts or IDs a paused desk still gets, beside what
    ``agent-ops message`` queued; empty means nothing is held.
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
        return not {item.message, item.id}.isdisjoint(notices) or any(
            wake.receipt_id(item.division, "", key) == item.id for key in sent
        )

    return keep


def flush[R: HerdrRun](
    desks: Desks[R], queue: str, keep: Callable[[Notice], bool] | None
) -> list[PointerResult]:
    """Flush ``queue``, leaving its mark while unread work is held back."""
    # Tells Garden that the mark waits only for ``resume``. Garden may read at any
    # time, so it is replaced or removed once, after the pass knows the answer.
    only_held = desks.mark(queue).with_suffix(".held")
    try:
        return _pass(desks, queue, keep, only_held)
    except BaseException:
        # A leftover file would hide a stuck allowed notice from Garden.
        only_held.unlink(missing_ok=True)
        raise


def _pass[R: HerdrRun](
    desks: Desks[R],
    queue: str,
    keep: Callable[[Notice], bool] | None,
    only_held: Path,
) -> list[PointerResult]:
    if keep is None:
        results = pointer.flush(desks, queue)
        only_held.unlink(missing_ok=True)
        return results
    # A kill mid-send leaves a watermark that would hide an allowed notice.
    pointer.release(desks.mark(queue), queue, desks.forget)
    if not set(wake.unread_batch(queue)[0]) - set(desks.unread(queue)[0]):
        results = pointer.flush(desks, queue)
        only_held.unlink(missing_ok=True)
        return results
    results = []
    if desks.unread(queue)[0]:
        mark = desks.mark(queue)
        target, realert = wake.pointer_request(mark)
        results = pointer.flush(desks, queue)
        # A re-alert is spent once typed; restoring it would type it every pass.
        spent = any(r.typed and realert in r.notified for r in results)
        kept = f"{target}\n{realert}" if realert and not spent else target
        wake.keep_mark(mark, kept or queue)
    if desks.unread(queue)[0]:
        only_held.unlink(missing_ok=True)
    else:
        name = queue.removeprefix("agent:")
        found = divisions.find_desk(name, divisions.load_divisions())
        divisions.atomic_write(only_held, found.name if found else queue)
    return results
