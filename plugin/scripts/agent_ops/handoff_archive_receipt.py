"""Handoff archive receipt."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_records import Handoff, decode_handoff
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.handoff_migration import Migration


def archived_receipt(target: Path, root: Path, receipt: str) -> Handoff | None:
    """Look up a completed receipt while the caller holds the queue lock."""
    stem = f"inbox-{target.stem}" if target.parent != root else target.stem
    path = root.parent / "archive" / "handoffs" / f"{stem}.jsonl"
    try:
        with path.open(encoding="utf-8") as rows:
            for line in rows:
                if (
                    (row := loads_object(line)) is not None
                    and row.get("id") == receipt
                    and (item := decode_handoff(row)) is not None
                    and item.done is not None
                ):
                    return item
    except FileNotFoundError:
        return None
    return None


def refresh_receipt(
    target: Path, migration: Migration, existing: Handoff, incoming: Handoff
) -> Handoff:
    """Refresh a pending prioritized receipt under the caller's queue locks."""
    if (
        existing.done is not None
        or existing.priority is None
        or incoming.priority is None
    ):
        return existing
    migration.require_committed(existing.id)
    updated = replace(
        existing,
        title=incoming.title,
        message=incoming.message,
        priority=incoming.priority,
        decision_notice=incoming.decision_notice or existing.decision_notice,
    )
    if updated != existing:
        rows = read_queue(target)
        for row in rows:
            if row.get("id") == existing.id:
                row.update(updated.to_dict())
        divisions.write_json_list(target, rows)
    return updated
