"""Capture an immutable pair of historical usage sources for offline auditing."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


class JsonObject(dict[str, object]):
    """Decoded JSON mapping with string keys."""


CAPTURE_FILES = ("dashboard.sqlite3", "completions.jsonl", "rates.json")
WINDOW = (1797160020, 1797764820)


def readonly(path: Path, *, frozen: bool = False) -> sqlite3.Connection:
    """Open the source through SQLite or a sealed copy without sidecars."""
    immutable = "&immutable=1" if frozen else ""
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro{immutable}", uri=True)


def copy_database(source: Path, destination: Path) -> dict[str, object]:
    """Back up the transaction established by the schema read, including WAL commits."""
    with closing(readonly(source)) as live:
        _ = live.execute("BEGIN")
        pinned: object = live.execute(
            "SELECT name FROM sqlite_schema LIMIT 1"
        ).fetchone()
        if pinned is None:
            raise ValueError("Source database schema is empty")
        cutoff = time.time_ns()
        raw_schema: object = live.execute("PRAGMA user_version").fetchone()
        match raw_schema:
            case (int(schema),):
                pass
            case _:
                raise ValueError("Missing SQLite schema version")
        with closing(sqlite3.connect(destination)) as copied:
            live.backup(copied)
            _ = copied.execute("PRAGMA journal_mode=DELETE")
            if copied.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Frozen SQLite integrity check failed")
    return {"cutoff_ns": cutoff, "user_version": schema}


def copy_completions(source: Path, destination: Path) -> dict[str, int]:
    """Freeze the complete-line prefix at open and verify identity and content."""
    with source.open("rb") as stream:
        cutoff = time.time_ns()
        opened = os.fstat(stream.fileno())
        data = stream.read(opened.st_size)
        if len(data) != opened.st_size:
            raise ValueError("Completion source truncated during capture")
        boundary = data.rfind(b"\n") + 1
        prefix = data[:boundary]
        _ = destination.write_bytes(prefix)
        _ = stream.seek(0)
        verified_prefix = stream.read(boundary)
        current = source.stat()
        if (
            (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
            or current.st_size < opened.st_size
            or prefix != verified_prefix
        ):
            raise ValueError("Completion source rotated, truncated or changed")
    return {
        "cutoff_ns": cutoff,
        "device": opened.st_dev,
        "inode": opened.st_ino,
        "size_at_open": opened.st_size,
        "boundary": boundary,
        "lines": prefix.count(b"\n"),
        "omitted_trailing_bytes": opened.st_size - boundary,
    }


def fingerprint(path: Path) -> dict[str, int | str]:
    with path.open("rb") as stream:
        return {
            "bytes": os.fstat(stream.fileno()).st_size,
            "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
        }


def write_json(path: Path, data: object) -> None:
    _ = path.write_text(
        json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )


def read_json(path: Path) -> object:
    decoded: object = json.loads(
        path.read_text(encoding="utf-8"), object_pairs_hook=JsonObject
    )
    return decoded


def seal(path: Path) -> None:
    path.chmod(0o400)
