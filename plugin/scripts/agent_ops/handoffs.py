"""Deterministic file-backed handoff queue from general oversee to division leaders."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.handoff_identity import canonical_division
from agent_ops.handoff_migration import Migration, mode
from agent_ops.handoff_records import (
    DuplicateHandoffError,
    decode_handoff,
    unique_entry,
)
from agent_ops.handoff_records import (
    Handoff as Handoff,
)
from agent_ops.handoff_records import (
    HandoffInput as HandoffInput,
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
    canonical = canonical_division(item.division)
    oversee = canonical == divisions.OVERSEE_DIVISION
    created = Handoff(
        id=receipt or divisions.make_id("h", moment),
        division=canonical,
        title=item.title.strip(),
        message=item.message.strip(),
        created=moment,
        repo=item.repo.strip(),
        run_length=item.run_length.strip(),
        inbox=item.inbox or (oversee and mode() == "inbox"),
        after_handoff=item.after_handoff,
    )
    target = division_file(canonical, inbox=created.inbox)
    with divisions.file_lock(handoffs_dir() / "queues"), divisions.file_lock(target):
        prior = unique_entry(Migration(handoffs_dir()).entries(), created.id)
        if prior is not None:
            path, existing_item = prior
            if (
                existing_item.division != canonical
                or not receipt
                or (not oversee and path != target)
            ):
                raise DuplicateHandoffError(created.id)
            return existing_item
        divisions.write_json_list(
            target, [*divisions.read_json_list(target), created.to_dict()]
        )
    return created


def list_handoffs(
    division: str | None = None,
    *,
    include_done: bool = False,
    status: str | None = None,
    inbox: bool = False,
) -> list[Handoff]:
    """Return queued handoffs across all divisions or one division."""
    status = status or ("all" if include_done else "pending")
    with divisions.file_lock(Migration(handoffs_dir()).journal):
        items = list(Migration(handoffs_dir()).entries())
    return sorted(
        (
            item
            for _, item in items
            if (not division or item.division == division)
            and item.matches(status, inbox=inbox)
        ),
        key=lambda item: item.created,
    )


def update_handoff(
    handoff_id: str,
    change: Callable[[Handoff], Handoff],
    *,
    queue: Path | None = None,
) -> Handoff | None:
    """Apply ``change`` to ``handoff_id`` under its division lock; return the result."""
    migration = Migration(handoffs_dir())
    with divisions.file_lock(handoffs_dir() / "queues"):
        found = unique_entry(migration.entries(), handoff_id)
        if found is None or (queue is not None and found[0] != queue):
            return None
        path, _ = found
        migration.require_committed(handoff_id)
        with divisions.file_lock(path):
            return _update_row(path, handoff_id, change)


def _update_row(
    path: Path, handoff_id: str, change: Callable[[Handoff], Handoff]
) -> Handoff | None:
    rows = divisions.read_json_list(path)
    for row in rows:
        item = decode_handoff(row)
        if item is not None and item.id == handoff_id:
            updated = change(item)
            if updated != item:
                row.update(updated.to_dict())
                divisions.write_json_list(path, rows)
            return updated
    return None


def find_handoff(handoff_id: str) -> Handoff | None:
    """Return the unique handoff, including completed records."""
    with divisions.file_lock(Migration(handoffs_dir()).journal):
        found = unique_entry(Migration(handoffs_dir()).entries(), handoff_id)
    return found[1] if found is not None else None


def duplicate_ids() -> set[str]:
    """Find IDs claimed by multiple rows, including historical receipts."""
    counts = Counter(item.id for item in list_handoffs(include_done=True))
    return {handoff_id for handoff_id, count in counts.items() if count > 1}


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
