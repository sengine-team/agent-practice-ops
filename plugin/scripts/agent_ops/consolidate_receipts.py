"""Write-ahead receipts for consolidating active records."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import consolidate
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@dataclass(frozen=True)
class Change:
    path: Path
    index: int
    before: JsonObject
    after: JsonObject


def ledger_path(state: Path) -> Path:
    return state / "consolidate" / "receipts.jsonl"


def read_lines(path: Path) -> list[tuple[str, JsonObject]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except FileNotFoundError:
        return []
    records: list[tuple[str, JsonObject]] = []
    for line in lines:
        row = loads_object(line)
        if row is None:
            raise consolidate.StateError(f"Invalid JSON record in {path}")
        records.append((line, row))
    return records


def receipts(state: Path) -> list[JsonObject]:
    return [row for _, row in read_lines(ledger_path(state))]


def append(path: Path, **fields: object) -> None:
    with path.open("a", encoding="utf-8") as handle:
        _ = handle.write(json.dumps(fields) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def phases(events: Sequence[JsonObject]) -> dict[str, str]:
    phases: dict[str, str] = {}
    for row in events:
        ident, action = row.get("id"), row.get("action")
        if not isinstance(ident, str) or action not in (
            "apply",
            "applied",
            "undo",
            "undone",
        ):
            raise consolidate.StateError("Invalid consolidation receipt event")
        phases[ident] = action
    return phases


def decode_changes(state: Path, event: JsonObject) -> list[Change]:
    changes = event.get("changes")
    if not is_list(changes) or len(changes) < 2:
        raise consolidate.StateError("Invalid consolidation receipt changes")
    result: list[Change] = []
    for change in changes:
        if not isinstance(change, JsonObject):
            raise consolidate.StateError("Invalid consolidation receipt change")
        path, index = change.get("path"), change.get("index")
        before, after = change.get("before"), change.get("after")
        valid_path = isinstance(path, str) and re.fullmatch(
            r"(?:briefs|handoffs(?:/inbox)?)/[^/]+\.json", path
        )
        if (
            not isinstance(path, str)
            or not valid_path
            or not isinstance(index, int)
            or index < 0
        ):
            raise consolidate.StateError("Invalid consolidation receipt location")
        if not isinstance(before, JsonObject) or not isinstance(after, JsonObject):
            raise consolidate.StateError("Invalid consolidation receipt rows")
        if not isinstance(before.get("id"), str) or before["id"] != after.get("id"):
            raise consolidate.StateError("Invalid consolidation receipt change")
        result.append(Change(state / path, index, before, after))
    return result
