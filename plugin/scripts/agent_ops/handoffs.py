"""Deterministic file-backed handoff queue from general oversee to division leaders."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.handoff_records import (
    Handoff as Handoff,
)
from agent_ops.handoff_records import (
    HandoffInput as HandoffInput,
)
from agent_ops.handoff_records import (
    decode_handoff,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def handoffs_dir() -> Path:
    return divisions.state_path() / "handoffs"


def division_file(division: str, *, inbox: bool = False) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    folder = handoffs_dir() / "inbox" if inbox else handoffs_dir()
    return folder / f"{safe}.json"


def _queue_files() -> list[Path]:
    folder = handoffs_dir()
    return sorted(folder.glob("*.json")) + sorted((folder / "inbox").glob("*.json"))


def read_handoffs(path: Path) -> list[Handoff]:
    return [
        item
        for raw in divisions.read_json_list(path)
        if (item := decode_handoff(raw)) is not None
    ]


def write_handoffs(path: Path, items: list[Handoff]) -> None:
    divisions.write_json_list(path, [item.to_dict() for item in items])


def add_handoff(
    item: HandoffInput, *, now: float | None = None, receipt: str = ""
) -> Handoff:
    """Append a new undelivered handoff to ``item.division``'s queue."""
    moment = time.time() if now is None else now
    loaded = divisions.load_divisions()
    matched = divisions.find_division(item.division, loaded)
    canonical = matched.name if matched is not None else item.division.strip()
    created = Handoff(
        id=receipt or divisions.make_id("h", moment),
        division=canonical,
        title=item.title.strip(),
        message=item.message.strip(),
        created=moment,
        repo=item.repo.strip(),
        run_length=item.run_length.strip(),
        inbox=item.inbox,
    )
    target = division_file(canonical, inbox=item.inbox)
    with divisions.file_lock(target):
        existing = read_handoffs(target)
        prior = next((entry for entry in existing if entry.id == created.id), None)
        if prior is not None:
            return prior
        existing.append(created)
        write_handoffs(target, existing)
    return created


def list_handoffs(
    division: str | None = None, *, include_done: bool = False
) -> list[Handoff]:
    """Return queued handoffs across all divisions or one division."""
    found: list[Handoff] = []
    for path in _queue_files():
        for item in read_handoffs(path):
            if division and item.division != division:
                continue
            if not include_done and item.done is not None:
                continue
            found.append(item)
    found.sort(key=lambda h: h.created)
    return found


def update_handoff(
    handoff_id: str,
    change: Callable[[Handoff], Handoff],
    *,
    queue: Path | None = None,
) -> Handoff | None:
    """Apply ``change`` to ``handoff_id`` under its division lock; return the result."""
    for path in _queue_files() if queue is None else [queue]:
        with divisions.file_lock(path):
            items = read_handoffs(path)
            for idx, item in enumerate(items):
                if item.id != handoff_id:
                    continue
                items[idx] = change(item)
                write_handoffs(path, items)
                return items[idx]
    return None


def find_handoff(handoff_id: str) -> Handoff | None:
    """Return ``handoff_id`` from any division's queue, done or not."""
    return next(
        (h for h in list_handoffs(include_done=True) if h.id == handoff_id), None
    )


def acknowledge(item: Handoff, *, now: float) -> Handoff | None:
    """Record inbox receipt independently of completion, preserving the first time."""
    return update_handoff(
        item.id,
        lambda current: (
            replace(current, delivered=now) if current.delivered is None else current
        ),
        queue=division_file(item.division, inbox=True),
    )


def mark_done(handoff_id: str, *, now: float | None = None) -> Handoff | None:
    """Mark ``handoff_id`` completed and return the updated record."""
    moment = time.time() if now is None else now
    return update_handoff(
        handoff_id,
        lambda item: replace(
            item,
            delivered=moment if item.delivered is None else item.delivered,
            done=moment if item.done is None else item.done,
        ),
    )


def link_run(handoff_id: str, run_id: str) -> Handoff | None:
    """Record ``run_id`` as a run started for ``handoff_id``; reset its reminders."""
    return update_handoff(
        handoff_id,
        lambda item: replace(
            item,
            runs=(*item.runs, run_id) if run_id not in item.runs else item.runs,
            reminders=0,
        ),
    )
