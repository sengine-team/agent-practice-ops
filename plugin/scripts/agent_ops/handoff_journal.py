"""Raw queue input and journal record selection for an Oversee migration."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from pathlib import Path


class MigrationError(ValueError):
    """The Oversee queue cannot be migrated safely."""


def read_queue(path: Path) -> list[JsonObject]:
    try:
        raw: object = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
        )
    except FileNotFoundError:
        return []
    except (UnicodeError, ValueError) as exc:
        msg = f"Invalid migration ledger {path}."
        raise MigrationError(msg) from exc
    if not is_list(raw) or any(not isinstance(row, JsonObject) for row in raw):
        msg = f"Invalid migration ledger {path}."
        raise MigrationError(msg)
    return [row for row in raw if isinstance(row, JsonObject)]


def partition(
    rows: list[JsonObject], ids: set[str]
) -> tuple[list[JsonObject], list[JsonObject]]:
    keep: list[JsonObject] = []
    move: list[JsonObject] = []
    for row in rows:
        key = row.get("id")
        (move if isinstance(key, str) and key in ids else keep).append(row)
    return keep, move


def journal_ids(rows: list[JsonObject]) -> set[str]:
    ids = {key for row in rows if isinstance(key := row.get("id"), str) and key}
    if len(ids) != len(rows):
        msg = "Missing or duplicate IDs in Oversee migration journal."
        raise MigrationError(msg)
    return ids


def marked(row: JsonObject) -> JsonObject:
    return JsonObject(row, inbox=True)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_queue(path: Path, rows: list[JsonObject]) -> None:
    divisions.write_json_list(path, rows)
    with path.open("rb") as handle:
        os.fsync(handle.fileno())
    sync_directory(path.parent)
