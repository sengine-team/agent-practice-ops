"""Mutable handoff queue operations."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_migration import Migration
from agent_ops.handoff_records import Handoff, decode_handoff, unique_entry
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def handoffs_dir(state_dir: Path | None = None) -> Path:
    """Return the handoff root for the requested Agent Ops state directory."""
    return (divisions.state_path() if state_dir is None else state_dir) / "handoffs"


def division_file(
    division: str, *, inbox: bool = False, state_dir: Path | None = None
) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    root = handoffs_dir(state_dir)
    folder = root / "inbox" if inbox else root
    return folder / f"{safe}.json"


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
    )
    if updated != existing:
        rows = read_queue(target)
        for row in rows:
            if row.get("id") == existing.id:
                row.update(updated.to_dict())
        divisions.write_json_list(target, rows)
    return updated


def update_handoff(
    handoff_id: str,
    change: Callable[[Handoff], Handoff],
    *,
    queue: Path | None = None,
) -> Handoff | None:
    """Apply a queue-local change under the shared queue lock."""
    root = handoffs_dir()
    migration = Migration(root)
    with divisions.file_lock(root / "queues"):
        found = unique_entry(migration.entries(), handoff_id)
        if found is None or (queue is not None and found[0] != queue):
            return None
        path, _ = found
        migration.require_committed(handoff_id)
        with divisions.file_lock(path):
            rows = read_queue(path)
            for row in rows:
                item = decode_handoff(row)
                if item is None or item.id != handoff_id:
                    continue
                updated = change(item)
                if updated != item:
                    row.update(updated.to_dict())
                    divisions.write_json_list(path, rows)
                return updated
    return None


def find_handoff(handoff_id: str) -> Handoff | None:
    """Return the unique handoff, including completed records."""
    root = handoffs_dir()
    with divisions.file_lock(Migration(root).journal):
        found = unique_entry(Migration(root).entries(), handoff_id)
    return found[1] if found is not None else None


def require_open_order(handoff_id: str) -> None:
    """Raise ValueError unless an empty id or an open handoff is named."""
    hid = handoff_id.strip()
    if not hid:
        return
    item = find_handoff(hid)
    if item is None:
        msg = f"No handoff {hid}."
        raise ValueError(msg)
    if item.done is not None:
        msg = f"Handoff {hid} is done; queue a new one to keep building."
        raise ValueError(msg)


def duplicate_ids() -> set[str]:
    """Find IDs claimed by multiple historical queue records."""
    counts: dict[str, int] = {}
    root = handoffs_dir()
    with divisions.file_lock(Migration(root).journal):
        items = [item for _, item in Migration(root).entries()]
    for item in items:
        counts[item.id] = counts.get(item.id, 0) + 1
    return {handoff_id for handoff_id, count in counts.items() if count > 1}


def acknowledge(item: Handoff, *, now: float) -> Handoff | None:
    """Record the first inbox receipt without completing its handoff."""
    return update_handoff(
        item.id,
        lambda current: (
            replace(current, delivered=now) if current.delivered is None else current
        ),
        queue=division_file(item.division, inbox=True),
    )


def mark_done(handoff_id: str, *, now: float | None = None) -> Handoff | None:
    """Mark a handoff complete, retaining its first receipt time."""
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
    """Link a started run and reset its standing reminder cycle."""
    return update_handoff(
        handoff_id,
        lambda item: (
            item
            if run_id in item.runs
            else replace(
                item,
                runs=(*item.runs, run_id),
                reminded=None,
                reminders=0,
                escalated=False,
            )
        ),
    )
