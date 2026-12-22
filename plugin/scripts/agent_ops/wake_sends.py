"""Count how often each inbox notice was pointed at, so old mail stops repeating."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import handoffs
from agent_ops.wake_notified import notified_batches, read_rows
from agent_ops.wake_pointer_files import file_lock, notified_mark, write_atomic

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from contextlib import AbstractContextManager
    from pathlib import Path

SEND_CEILING = 10

type _Counts = dict[str, tuple[int, bool]]


def _path(queue: str) -> Path:
    return notified_mark(queue).with_suffix(".sends")


def _sends(raw: object) -> int:
    """An unreadable count is at the ceiling, so its notice cannot retype forever."""
    return raw if type(raw) is int else SEND_CEILING


def _load(path: Path) -> _Counts:
    """Map each notice ID to its sends and whether its ceiling was alerted."""
    return {
        str(row.get("id")): (_sends(row.get("sends")), row.get("alerted") is True)
        for row in read_rows(path)
    }


def _save(path: Path, counts: _Counts) -> None:
    rows = [
        {"id": key, "sends": sends, "alerted": alerted}
        for key, (sends, alerted) in sorted(counts.items())
    ]
    write_atomic(path, json.dumps(rows, indent=2) + "\n")


def _add(queue: str, ids: Sequence[str], step: int) -> None:
    """Add ``step`` sends to ``ids``, dropping notices that are no longer unread."""
    queue = handoffs.canonical_division(queue, allow_desk=True)
    inbox = handoffs.list_handoffs(queue, inbox=True)
    unread = {item.id for item in inbox if item.delivered is None}
    path = _path(queue)
    with file_lock(path):
        counts = _load(path)
        for key in ids:
            sends, alerted = counts.get(key, (0, False))
            counts[key] = (sends + step, alerted)
        kept = unread | set(ids)
        _save(path, {key: row for key, row in counts.items() if key in kept})


def capped(queue: str) -> set[str]:
    """The notices that have used up their sends and trigger no more pointers."""
    counts = _load(_path(queue))
    return {key for key, (sends, _) in counts.items() if sends >= SEND_CEILING}


def counted_send(
    queue: str,
    ids: Sequence[str],
    send_fn: Callable[[], str],
    typed_nothing: Callable[[str], bool],
) -> str:
    """Count the send before it happens, so a kill cannot make it free."""
    _add(queue, ids, 1)
    error = send_fn()
    if error and typed_nothing(error):
        _add(queue, ids, -1)
    return error


def alert_lock() -> AbstractContextManager[None]:
    """Make checking for unalerted notices and filing their alert one step.

    Its own file: a pass holds the handoff queues lock while it takes a
    ``.sends`` lock, and filing an alert takes the queues lock.
    """
    return file_lock(notified_mark("oversee").with_name("ceiling-alerts"))


def muted_notices() -> dict[str, list[str]]:
    """Each desk's capped notices that were never confirmed nor alerted."""
    folder = notified_mark("oversee").parent
    found: dict[str, list[str]] = {}
    for path in sorted(folder.glob("*.sends")):
        queue = path.stem
        announced = notified_batches(queue)
        ids = [
            key
            for key, (sends, alerted) in _load(path).items()
            if sends >= SEND_CEILING and not alerted and key not in announced
        ]
        if ids:
            found[queue] = ids
    return found


def mark_alerted(queue: str, notices: Sequence[str]) -> None:
    path = _path(queue)
    with file_lock(path):
        counts = _load(path)
        done = {key: (counts[key][0], True) for key in notices if key in counts}
        _save(path, counts | done)
