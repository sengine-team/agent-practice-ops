"""Durable FIFO of dispatches held for local RAM, and recent local launches."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.dispatch_queue_rows import CorruptError, parse
from agent_ops.dispatch_queue_rows import QueuedDispatch as QueuedDispatch
from agent_ops.divisions import OVERSEE_DIVISION, atomic_write, file_lock, state_path
from agent_ops.priority import effective

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def queue_file() -> Path:
    """Return ``<state>/dispatch-queue.json``."""
    return state_path() / "dispatch-queue.json"


def _load(path: Path) -> tuple[list[QueuedDispatch], list[float]]:
    """Read the store under its lock; move a corrupt file aside with a blocker brief."""
    try:
        return parse(path)
    except CorruptError as exc:
        aside = path.with_name(f"{path.name}.corrupt-{time.time():.0f}")
        _ = path.replace(aside)
        _ = briefs.add_brief(
            briefs.BriefInput(
                division=OVERSEE_DIVISION,
                title="Dispatch queue store was corrupt; moved aside",
                summary=f"{path} could not be read ({exc}). It was moved to {aside} "
                "and the queue starts empty, so dispatches queued in it will not "
                "launch. Inspect that file and dispatch again what is still needed.",
                severity="blocker",
            )
        )
        return [], []


def _write(path: Path, queue: list[QueuedDispatch], launches: list[float]) -> None:
    body = {"queue": [entry.to_json() for entry in queue], "launches": launches}
    atomic_write(path, json.dumps(body, indent=2) + "\n")


def _update(change: Callable[[list[QueuedDispatch]], list[QueuedDispatch]]) -> None:
    path = queue_file()
    with file_lock(path):
        queue, launches = _load(path)
        _write(path, change(queue), launches)


def entries(
    now: float | None = None, *, read_only: bool = False
) -> tuple[QueuedDispatch, ...]:
    """List in aged order, or oldest first. Read-only callers receive corruption errors."""
    path = queue_file()
    if read_only:
        queue, _ = parse(path)
    else:
        with file_lock(path):
            queue, _ = _load(path)
    if now is None:
        return tuple(sorted(queue, key=lambda e: e.queued_at))
    return tuple(sorted(queue, key=lambda e: (aged(e, now), e.queued_at)))


def aged(entry: QueuedDispatch, now: float) -> int:
    """The entry's priority rank after aging; 0 is highest."""
    return effective(entry.priority, now - entry.queued_at)


def enqueue(entry: QueuedDispatch) -> int:
    """Append ``entry`` and return its 1-based position in aged-priority order."""
    path = queue_file()
    with file_lock(path):
        queue, launches = _load(path)
        _write(path, [*queue, entry], launches)
    now = entry.queued_at
    return 1 + sum((aged(e, now), e.queued_at) < (aged(entry, now), now) for e in queue)


def remove(entry_id: str, *, keep_live: bool = False) -> QueuedDispatch | None:
    """Drop one entry and return it; ``keep_live`` keeps one whose launch still runs."""
    found: list[QueuedDispatch] = []

    def drop(queue: list[QueuedDispatch]) -> list[QueuedDispatch]:
        found.extend(e for e in queue if e.id == entry_id)
        live = keep_live and any(
            e.launching_pid and not e.stale(time.time()) for e in found
        )
        return queue if live else [e for e in queue if e.id != entry_id]

    _update(drop)
    return found[0] if found else None


def mark(entry_id: str, **fields: bool | int | float) -> None:
    """Set flags such as ``wait_briefed`` or a cleared launch on one entry."""
    _update(
        lambda queue: [replace(e, **fields) if e.id == entry_id else e for e in queue]
    )


def set_priority(entry_id: str, rank: int) -> bool:
    """Set ``priority`` on one queued entry; return False if absent."""
    found: list[bool] = []

    def change(queue: list[QueuedDispatch]) -> list[QueuedDispatch]:
        found.append(any(e.id == entry_id for e in queue))
        return [replace(e, priority=rank) if e.id == entry_id else e for e in queue]

    _update(change)
    return bool(found and found[0])


def claim(entry_id: str, pid: int, now: float) -> QueuedDispatch | None:
    """Mark the entry launching by ``pid`` before its launch; None if gone or claimed."""
    found: list[QueuedDispatch] = []

    def take(queue: list[QueuedDispatch]) -> list[QueuedDispatch]:
        found.extend(e for e in queue if e.id == entry_id and not e.launching_pid)
        if not found:
            return queue
        mine = replace(found[0], launching_pid=pid, launching_at=now)
        return [mine if e.id == entry_id else e for e in queue]

    _update(take)
    return found[0] if found else None


def reserve_launch(now: float, window_s: float, admit: Callable[[int], bool]) -> bool:
    """Under one lock, count recent local launches, ask ``admit``, and stamp ``now``."""
    path = queue_file()
    with file_lock(path):
        queue, launches = _load(path)
        kept = [t for t in launches if 0 <= now - t < window_s]
        if not admit(len(kept)):
            return False
        _write(path, queue, [*kept, now])
        return True


def drop_launch(stamp: float) -> None:
    """Forget one reserved launch whose dispatch failed or went to another host."""
    path = queue_file()
    with file_lock(path):
        queue, launches = _load(path)
        if stamp in launches:
            launches.remove(stamp)
            _write(path, queue, launches)


def pending_launches(now: float, window_s: float) -> int:
    """Count local launches inside ``window_s`` whose RAM may not show yet."""
    path = queue_file()
    with file_lock(path):
        _, launches = _load(path)
    return sum(1 for t in launches if 0 <= now - t < window_s)
