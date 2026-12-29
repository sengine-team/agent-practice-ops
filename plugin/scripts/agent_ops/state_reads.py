"""Strict reads for state files that are saved back, and durable renames."""

from __future__ import annotations

import json
import os
from os import open as open_descriptor
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path


class StateReadError(Exception):
    """A state file exists but cannot be read, so it must not be saved over.

    Deliberately neither an OSError nor a ValueError: older handlers for those
    would swallow it before it reached the operator.
    """

    def __init__(self, path: Path, why: object) -> None:
        super().__init__(f"Cannot read state file {path} ({why}); left unchanged.")
        self.path: Path = path


def read_state(path: Path, empty: str) -> object:
    """Parse a state file; only a missing file reads as ``empty``."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        if path.is_symlink():  # its target is gone, which is not "never written"
            raise StateReadError(path, exc) from exc
        text = empty
    except (OSError, UnicodeError) as exc:
        raise StateReadError(path, exc) from exc
    try:
        return json.loads(text, object_pairs_hook=JsonObject)
    except (ValueError, RecursionError) as exc:
        raise StateReadError(path, exc) from exc


def read_json_list_strict(path: Path) -> list[JsonObject]:
    """Read an array of objects that the caller will save back."""
    data = read_state(path, "[]")
    rows = [row for row in data if isinstance(row, JsonObject)] if is_list(data) else []
    if not is_list(data) or len(rows) != len(data):
        raise StateReadError(path, "not a list of objects")
    return rows


def read_json_object_strict(path: Path) -> JsonObject:
    """Read an object that the caller will save back."""
    data = read_state(path, "{}")
    if not isinstance(data, JsonObject):
        raise StateReadError(path, "not an object")
    return data


def object_to_update(path: Path) -> JsonObject | None:
    """Read a bookkeeping object to rewrite, or None after logging a bad file."""
    try:
        return read_json_object_strict(path)
    except StateReadError as exc:
        import logging

        logging.getLogger(__name__).error("%s", exc)
        return None


def rows_to_save(
    path: Path,
    items: Iterable[Mapping[str, object]],
    known: frozenset[str],
    decodes: Callable[[JsonObject], bool],
) -> list[dict[str, object]]:
    """``items``, plus whatever in ``path`` this version cannot read.

    Rows that do not decode come back unchanged, and so do the unknown fields of
    the rows that do, matched by ``id``.
    """
    unread: list[dict[str, object]] = []
    extras: dict[object, dict[str, object]] = {}
    for row in read_json_list_strict(path):
        if decodes(row):
            extras[row.get("id")] = {k: v for k, v in row.items() if k not in known}
        else:
            unread.append(dict(row))
    return [*unread, *({**extras.get(item.get("id"), {}), **item} for item in items)]


def alert_operator(message: str) -> None:
    """Show a desktop alert, for when the brief store itself cannot be used."""
    import logging
    import subprocess

    try:
        _ = subprocess.run(
            ["notify-send", "agent-ops", message], check=False, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logging.getLogger(__name__).error("Could not alert the operator: %s", exc)


def sync_directory(path: Path) -> None:
    """Make a rename inside ``path`` durable."""
    folder = open_descriptor(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
