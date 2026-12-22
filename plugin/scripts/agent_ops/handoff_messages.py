"""Atomic durable messages linked to queued or open handoffs."""

from __future__ import annotations

import time
from contextlib import ExitStack
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from agent_ops import divisions, handoffs, inbox_cutover
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_migration import Migration
from agent_ops.handoff_records import decode_handoff, unique_entry
from agent_ops.jsontypes import JsonObject

type SourceState = Literal["queued", "open"]

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class SourceMessage:
    """The source state that authorizes a single durable message."""

    handoff_id: str
    state: SourceState
    generation: int | None = None
    runs: tuple[str, ...] = ()
    now: float | None = None
    receipt: str = ""
    state_dir: Path | None = None


def add_source_message(
    item: handoffs.HandoffInput, source: SourceMessage
) -> handoffs.Handoff | None:
    """Queue ``item`` and advance its source under one handoff queue lock."""
    moment = time.time() if source.now is None else source.now
    canonical = handoffs.canonical_division(item.division, allow_desk=True)
    created = handoffs.Handoff(
        id=source.receipt or divisions.make_id("h", moment),
        division=canonical,
        title=item.title.strip(),
        message=item.message.strip(),
        created=moment,
        repo=item.repo.strip(),
        run_length=item.run_length.strip(),
        inbox=True,
        after_handoff=item.after_handoff,
        priority=item.priority,
    )
    root = handoffs.handoffs_dir(source.state_dir)
    target = handoffs.division_file(canonical, inbox=True, state_dir=source.state_dir)
    with divisions.file_lock(root / "queues"):
        inbox_cutover.require_unfenced_inbox(canonical, source.state_dir)
        migration = Migration(root)
        found_source = unique_entry(migration.entries(), source.handoff_id)
        if found_source is None or not _source_is_current(found_source[1], source):
            return None
        prior = unique_entry(migration.entries(), created.id)
        if prior is not None and prior[0] != target:
            raise handoffs.DuplicateHandoffError(created.id)
        if not _write_message_and_source(found_source[0], target, created, source):
            return None
    return created


def _write_message_and_source(
    source_path: Path,
    target_path: Path,
    message: handoffs.Handoff,
    source: SourceMessage,
) -> bool:
    paths = sorted({source_path, target_path}, key=str)
    with ExitStack() as locks:
        for path in paths:
            _ = locks.enter_context(divisions.file_lock(path))
        source_rows = read_queue(source_path)
        target_rows = (
            source_rows if source_path == target_path else read_queue(target_path)
        )
        current = _find(source_rows, source.handoff_id)
        if current is None or not _source_is_current(current, source):
            return False
        _replace(
            source_rows, source.handoff_id, _advance(current, source, message.created)
        )
        if not any(row.get("id") == message.id for row in target_rows):
            target_rows.append(JsonObject(message.to_dict()))
        if source_path == target_path:
            divisions.write_json_list(source_path, source_rows)
        else:
            divisions.write_json_list(target_path, target_rows)
            divisions.write_json_list(source_path, source_rows)
    return True


def _source_is_current(item: handoffs.Handoff, source: SourceMessage) -> bool:
    if source.state == "queued":
        return item.done is None and item.delivered is None
    return (
        item.done is None
        and source.generation is not None
        and item.reminders == source.generation
        and item.runs == source.runs
    )


def _advance(
    item: handoffs.Handoff, source: SourceMessage, moment: float
) -> handoffs.Handoff:
    if source.state == "queued":
        return replace(item, delivered=moment)
    return replace(item, reminded=moment, reminders=item.reminders + 1)


def _find(rows: list[JsonObject], handoff_id: str) -> handoffs.Handoff | None:
    return next(
        (
            item
            for row in rows
            if (item := decode_handoff(row)) is not None and item.id == handoff_id
        ),
        None,
    )


def _replace(rows: list[JsonObject], handoff_id: str, item: handoffs.Handoff) -> None:
    for row in rows:
        if row.get("id") == handoff_id:
            row.update(item.to_dict())
            return
    msg = f"Handoff {handoff_id} disappeared during update."
    raise ValueError(msg)
