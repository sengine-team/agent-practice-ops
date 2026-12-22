"""Restore a consolidation receipt from the active queues and garden archives."""

from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING

from agent_ops import consolidate, divisions_io
from agent_ops.consolidate_queues import locked, read_queue
from agent_ops.consolidate_receipts import (
    append,
    decode_changes,
    ledger_path,
    phases,
    read_lines,
    receipts,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from agent_ops.consolidate_receipts import Change


def _archive(state: Path, path: Path) -> Path:
    kind = path.parent.name
    if kind == "inbox":
        return state / "archive" / "handoffs" / f"inbox-{path.stem}.jsonl"
    return state / "archive" / kind / f"{path.stem}.jsonl"


def _archived_match(row: JsonObject, change: Change) -> bool:
    archived = JsonObject(row)
    stamp = archived.pop("archived_at", None)
    if (
        change.path.parent.name == "briefs"
        and change.after.get("resolved") is None
        and archived.get("resolved") == stamp
    ):
        # Upkeep may age out the open survivor and set its resolution time.
        archived.pop("resolved", None)
        if "resolved" in change.after:
            archived["resolved"] = None
    return archived == change.after


def _restore_row(
    active: dict[Path, list[JsonObject]],
    change: Change,
    matches: Sequence[tuple[Path, int, JsonObject]],
    *,
    archived: bool,
    retry: bool,
) -> Path:
    record_id = change.before["id"]
    if len(matches) == 1:
        path, index, row = matches[0]
        if row != change.after and not (retry and row == change.before):
            raise consolidate.StateError(
                f"Record {record_id} changed since consolidation"
            )
        active[path][index] = change.before
        return path
    if not matches and archived:
        active[change.path].insert(change.index, change.before)
        return change.path
    raise consolidate.StateError(
        f"Record {record_id} changed or is missing or ambiguous"
    )


def _restore_rows(
    state: Path,
    changes: Sequence[Change],
    active: dict[Path, list[JsonObject]],
    history: dict[Path, list[tuple[str, JsonObject]]],
    *,
    retry: bool,
) -> tuple[set[Path], dict[Path, set[int]]]:
    dirty: set[Path] = set()
    removed: dict[Path, set[int]] = {}
    for change in sorted(changes, key=lambda c: c.index):
        record_id = change.before["id"]
        matches = [
            (path, idx, row)
            for path, rows in active.items()
            for idx, row in enumerate(rows)
            if row.get("id") == record_id
        ]
        archive = _archive(state, change.path)
        archived = [
            idx
            for idx, (_, row) in enumerate(history.get(archive, []))
            if row.get("id") == record_id and _archived_match(row, change)
        ]
        dirty.add(
            _restore_row(active, change, matches, archived=bool(archived), retry=retry)
        )
        if archived:
            removed.setdefault(archive, set()).update(archived)
    return dirty, removed


def _restore(
    state: Path,
    changes: Sequence[Change],
    *,
    retry: bool,
    mark_started: Callable[[], None],
) -> None:
    with locked(state, [c.path for c in changes]) as paths, ExitStack() as locks:
        archives = sorted({_archive(state, change.path) for change in changes})
        for path in archives:
            _ = locks.enter_context(divisions_io.file_lock(path))
        history = {path: read_lines(path) for path in archives}
        active = {path: read_queue(path) for path in paths}
        dirty, removed = _restore_rows(state, changes, active, history, retry=retry)
        mark_started()
        for path in sorted(dirty):
            divisions_io.write_json_list(path, active[path])
        for path, indices in removed.items():
            divisions_io.atomic_write(
                path,
                "".join(
                    line
                    for idx, (line, _) in enumerate(history[path])
                    if idx not in indices
                ),
            )


def undo(state: Path, ident: str, now: float) -> None:
    ledger = ledger_path(state)
    with divisions_io.file_lock(ledger):
        events = receipts(state)
        phase = phases(events).get(ident)
        if phase == "undone":
            return
        event = next(
            (
                row
                for row in events
                if row.get("id") == ident and row.get("action") == "apply"
            ),
            None,
        )
        if event is None:
            raise consolidate.StateError(f"Unknown consolidation receipt {ident}")
        changes = decode_changes(state, event)
        _restore(
            state,
            changes,
            retry=phase in ("apply", "undo"),
            mark_started=lambda: append(ledger, id=ident, action="undo", time=now),
        )
        append(ledger, id=ident, action="undone", time=now)
