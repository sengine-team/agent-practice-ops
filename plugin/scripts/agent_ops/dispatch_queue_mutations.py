"""Dispatch queue mutations."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.dispatch_queue_rows import (
    CorruptError,
    QueuedDispatch,
    parse_store,
    position,
)
from agent_ops.divisions import OVERSEE_DIVISION, atomic_write, file_lock, state_path

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def queue_file() -> Path:
    """Return ``<state>/dispatch-queue.json``."""
    return state_path() / "dispatch-queue.json"


def load(path: Path) -> tuple[list[QueuedDispatch], list[float], set[str]]:
    """Read the store under its lock; move a corrupt file aside with a blocker brief."""
    try:
        return parse_store(path)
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
        return [], [], set()


def write(
    path: Path, queue: list[QueuedDispatch], launches: list[float], admissions: set[str]
) -> None:
    body = {
        "queue": [entry.to_json() for entry in queue],
        "launches": launches,
        "admissions": sorted(admissions),
    }
    atomic_write(path, json.dumps(body, separators=(",", ":")) + "\n")


def update_queue(
    change: Callable[[list[QueuedDispatch]], list[QueuedDispatch]],
) -> None:
    path = queue_file()
    with file_lock(path):
        queue, launches, admissions = load(path)
        changed = change(queue)
        if changed != queue:
            write(path, changed, launches, admissions)


def enqueue(entry: QueuedDispatch) -> int:
    """Append ``entry`` and return its aged position, or zero for a replayed admission."""
    path = queue_file()
    with file_lock(path):
        queue, launches, admissions = load(path)
        if entry.id in admissions:
            return 0
        if entry.reserved_dispatch:
            admissions.add(entry.id)
        write(path, [*queue, entry], launches, admissions)
    return position(entry, queue)


def remove(entry_id: str, *, keep_live: bool = False) -> QueuedDispatch | None:
    """Drop one entry and return it; ``keep_live`` keeps one whose launch still runs."""
    found: list[QueuedDispatch] = []

    def drop(queue: list[QueuedDispatch]) -> list[QueuedDispatch]:
        found.extend(e for e in queue if e.id == entry_id)
        live = keep_live and any(
            e.launching_pid and not e.stale(time.time()) for e in found
        )
        return queue if live else [e for e in queue if e.id != entry_id]

    update_queue(drop)
    return found[0] if found else None
