"""Durable queue of allowlisted recipes waiting for the tick."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.divisions import atomic_write, file_lock, state_path
from agent_ops.recipe_exec.parse import decode_text
from agent_ops.recipe_exec.records import Claim, Record

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from agent_ops.recipe_exec.records import Status


def queue_path() -> Path:
    return state_path() / "recipes.json"


def log_file(recipe_id: str) -> Path:
    return state_path() / "recipe-logs" / f"{recipe_id}.log"


def load(path: Path | None = None) -> tuple[Record, ...]:
    """Read the queue. A missing file is empty; bad JSON raises."""
    target = queue_path() if path is None else path
    if not target.is_file():
        return ()
    return decode_text(target.read_text(encoding="utf-8"))


def save(rows: Sequence[Record], path: Path | None = None) -> None:
    target = queue_path() if path is None else path
    body = json.dumps([row.to_dict() for row in rows], indent=2) + "\n"
    atomic_write(target, body)


def append(record: Record) -> None:
    path = queue_path()
    with file_lock(path):
        save((*load(path), record), path)


def claim_one(
    now: float, *, recipe_id: str | None = None, skip: Collection[str] = ()
) -> Claim | None:
    """Mark the next due recipe running so a second tick will not start it."""
    path = queue_path()
    with file_lock(path):
        rows = load(path)
        chosen = _pick(rows, now, recipe_id, skip)
        if chosen is None:
            return None
        overdue = _overdue(chosen, now)
        started = chosen.started if overdue else now
        updated = replace(chosen, status="running", started=started)
        save(_replaced(rows, updated), path)
        return Claim(updated, overdue)


def mark_passed(recipe_id: str, brief_id: str) -> None:
    _mark(recipe_id, status="passed", brief_id=brief_id, dispatch_id="")


def mark_escalated(recipe_id: str, dispatch_id: str) -> None:
    _mark(recipe_id, status="escalated", brief_id="", dispatch_id=dispatch_id)


def _mark(recipe_id: str, *, status: Status, brief_id: str, dispatch_id: str) -> None:
    path = queue_path()
    with file_lock(path):
        rows = load(path)
        marked = (_apply(row, recipe_id, status, brief_id, dispatch_id) for row in rows)
        save(tuple(marked), path)


def _apply(
    row: Record, recipe_id: str, status: Status, brief_id: str, dispatch_id: str
) -> Record:
    if row.id != recipe_id:
        return row
    return replace(
        row,
        status=status,
        brief_id=brief_id or row.brief_id,
        dispatch_id=dispatch_id or row.dispatch_id,
    )


def _pick(
    rows: Sequence[Record], now: float, recipe_id: str | None, skip: Collection[str]
) -> Record | None:
    for row in rows:
        if row.id in skip or (recipe_id is not None and row.id != recipe_id):
            continue
        if row.status == "queued" or _overdue(row, now):
            return row
    return None


def _overdue(row: Record, now: float) -> bool:
    if row.status != "running":
        return False
    if row.started is None:
        return True
    return now - row.started >= row.timeout_s


def _replaced(rows: Sequence[Record], updated: Record) -> tuple[Record, ...]:
    return tuple(updated if row.id == updated.id else row for row in rows)
