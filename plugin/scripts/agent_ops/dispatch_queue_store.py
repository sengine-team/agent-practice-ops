"""Durable FIFO of dispatches held for local RAM, and recent local launches."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from agent_ops.dispatch_queue_rows import QueuedDispatch as QueuedDispatch
from agent_ops.dispatch_queue_rows import aged as aged
from agent_ops.dispatch_queue_rows import parse
from agent_ops.divisions import file_lock

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.dispatch_queue_release import Release

from agent_ops.dispatch_queue_mutations import enqueue as enqueue
from agent_ops.dispatch_queue_mutations import load as _load
from agent_ops.dispatch_queue_mutations import queue_file as queue_file
from agent_ops.dispatch_queue_mutations import remove as remove
from agent_ops.dispatch_queue_mutations import update_queue as _update
from agent_ops.dispatch_queue_mutations import write as _write


def entries(
    now: float | None = None, *, read_only: bool = False
) -> tuple[QueuedDispatch, ...]:
    """List in aged order, or oldest first. Read-only callers receive corruption errors."""
    path = queue_file()
    if read_only:
        queue, _ = parse(path)
    else:
        with file_lock(path):
            queue, _, _ = _load(path)
    if now is None:
        return tuple(sorted(queue, key=lambda e: e.queued_at))
    return tuple(sorted(queue, key=lambda e: (aged(e, now), e.queued_at)))


def _mark(ids: set[str], **fields: bool | int | float | str) -> bool:
    found = False

    def change(queue: list[QueuedDispatch]) -> list[QueuedDispatch]:
        nonlocal found
        found = any(e.id in ids for e in queue)
        return [replace(e, **fields) if e.id in ids else e for e in queue]

    _update(change)
    return found


def mark(entry_id: str, **fields: bool | int | float | str) -> None:
    """Set flags such as ``wait_briefed`` or a cleared launch on one entry."""
    _ = _mark({entry_id}, **fields)


def mark_briefed(ids: set[str]) -> None:
    """Persist all successful wait notifications in a single locked update."""
    _ = _mark(ids, wait_briefed=True)


def set_priority(entry_id: str, rank: int) -> bool:
    """Set ``priority`` on one queued entry; return False if absent."""
    return _mark({entry_id}, priority=rank)


def claim(
    entry_id: str, pid: int, now: float, *, release: Release | None = None
) -> QueuedDispatch | None:
    """Reserve a unique row and prevent replay of an exact release, including legacy IDs."""
    path = queue_file()
    with file_lock(path):
        queue, launches, admissions = _load(path)
        matches = [i for i, row in enumerate(queue) if row.id == entry_id]
        if len(matches) != 1:
            return None
        index = matches[0]
        row = queue[index]
        if row.launching_pid:
            return None
        if release is not None:
            receipt = f"release:{release.decision}"
            if row != release.entry or receipt in admissions:
                return None
            admissions.update((entry_id, receipt))
        queue[index] = replace(row, launching_pid=pid, launching_at=now)
        _write(path, queue, launches, admissions)
        return row


class _Launched(Protocol):
    @property
    def error(self) -> str: ...
    @property
    def undelivered(self) -> bool: ...
    @property
    def dispatch_id(self) -> str: ...
    @property
    def pane(self) -> str: ...


def unclaim_unstarted(
    entry_id: str, pid: int, at: float, result: _Launched | None
) -> None:
    """Free ``claim``'s reservation after a returned refusal with no dispatch or pane.

    A raised launch proves nothing. ``at`` guards against a reused PID.
    """
    if result is None or not result.error or result.undelivered:
        return
    if result.dispatch_id or result.pane:
        return

    def change(queue: list[QueuedDispatch]) -> list[QueuedDispatch]:
        return [
            replace(row, launching_pid=0, launching_at=0.0)
            if (row.id, row.launching_pid, row.launching_at) == (entry_id, pid, at)
            else row
            for row in queue
        ]

    _update(change)


def reserve_launch(now: float, window_s: float, admit: Callable[[int], bool]) -> bool:
    return reserve_in_order(now, window_s, lambda pending, _queue: admit(pending))


def reserve_in_order(
    now: float, window_s: float, admit: Callable[[int, list[QueuedDispatch]], bool]
) -> bool:
    """Test queue precedence and pending RAM against one locked generation."""
    path = queue_file()
    with file_lock(path):
        queue, launches, admissions = _load(path)
        kept = [t for t in launches if 0 <= now - t < window_s]
        if not admit(len(kept), queue):
            return False
        _write(path, queue, [*kept, now], admissions)
        return True


def drop_launch(stamp: float) -> None:
    """Forget one reserved launch whose dispatch failed or went to another host."""
    path = queue_file()
    with file_lock(path):
        queue, launches, admissions = _load(path)
        if stamp in launches:
            launches.remove(stamp)
            _write(path, queue, launches, admissions)


def pending_launches(now: float, window_s: float) -> int:
    """Count local launches inside ``window_s`` whose RAM may not show yet."""
    path = queue_file()
    with file_lock(path):
        _, launches, _ = _load(path)
    return sum(1 for t in launches if 0 <= now - t < window_s)
