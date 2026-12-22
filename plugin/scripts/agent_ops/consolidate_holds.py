"""Open merge-hold markers, read as strictly as the merge hold store reads them."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from pathlib import Path

HOLD_STORE = "merge-holds.json"


class StateError(RuntimeError):
    """A store that protects records exists but cannot be read."""


def _is_hold(row: object) -> bool:
    """Mirror ``_merge_hold_store._decode``: True when it would decode ``row``."""
    if not isinstance(row, JsonObject):
        return False
    receipts = row.get("action_receipts", [])
    return (
        is_list(receipts)
        and all(isinstance(item, JsonObject) for item in receipts)
        and all(
            isinstance(row.get(field), str) and row.get(field)
            for field in ("id", "key", "reason")
        )
        and row.get("authority") in ("owner", "lead")
        and isinstance(row.get("created"), int | float)
    )


def _markers(row: JsonObject) -> tuple[str, ...]:
    if isinstance(row.get("released"), int | float):
        return ()
    source = row.get("source", "cli")
    return (str(row["key"]), source if isinstance(source, str) else "cli")


def open_hold_ids(state: Path) -> set[str]:
    """Keys and sources of open merge holds; a malformed store raises."""
    path = state / HOLD_STORE
    msg = f"{path} is unreadable; fix or remove it."
    try:
        raw = path.read_text(encoding="utf-8").strip()
        rows: object = json.loads(raw or "[]", object_pairs_hook=JsonObject)
    except FileNotFoundError:
        return set()
    except ValueError as exc:
        raise StateError(msg) from exc
    if not is_list(rows) or not all(_is_hold(row) for row in rows):
        raise StateError(msg)
    holds = [row for row in rows if isinstance(row, JsonObject)]
    if len({row["id"] for row in holds}) != len(holds):
        raise StateError(msg)
    return {value for row in holds for value in _markers(row) if value}
