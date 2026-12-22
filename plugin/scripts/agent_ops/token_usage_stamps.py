"""Token usage stamps."""

from __future__ import annotations

import json
from pathlib import Path

from agent_ops.jsontypes import JsonObject
from agent_ops.token_usage_codec import resolve_grok_transcript
from agent_ops.transcript_archive import logical_path, resolve_source, source_stamp

LIMIT = 8 * 1024 * 1024


def file_stamp(path: Path) -> list[int]:
    try:
        info = path.stat()
    except OSError:
        return []
    return [
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    ]


def transcript_stamp(path: Path) -> tuple[str, list[int]] | None:
    try:
        stamp = list(source_stamp(path))
        return (str(resolve_source(path)), stamp) if stamp else None
    except OSError:
        return None


def rank(pair: tuple[str, JsonObject]) -> tuple[float, str]:
    key, entry = pair
    updated = entry.get("updated_at")
    return (
        updated
        if isinstance(updated, (int, float)) and not isinstance(updated, bool)
        else 0.0,
        key,
    )


def _encode(rows: list[tuple[str, JsonObject]]) -> bytes:
    return json.dumps(
        JsonObject(version=1, sessions=JsonObject(rows)), separators=(",", ":")
    ).encode()


def bounded_snapshot(rows: list[tuple[str, JsonObject]]) -> bytes:
    """Keep the largest prefix that fits, reusing its encoded bytes."""
    data = _encode(rows)
    if len(data) <= LIMIT:
        return data
    low, high = 0, len(rows) - 1
    best = _encode([])
    while low < high:
        middle = (low + high + 1) // 2
        candidate = _encode(rows[:middle])
        if len(candidate) <= LIMIT:
            low = middle
            best = candidate
        else:
            high = middle - 1
    return best


def canonical_transcript(path: Path, host: str) -> Path:
    """Map historical host aliases to the transcript source used today."""
    logical = logical_path(path)
    if host.strip().lower() == "grok" or "/.grok/" in str(logical).lower():
        return resolve_grok_transcript(logical)
    return logical


def entry_matches(
    entry: JsonObject,
    session: Path,
    transcript: Path,
    host: str,
    updated_at: float,
) -> bool:
    canonical = canonical_transcript(transcript, host)
    old_host = entry.get("host")
    old_logical = entry.get("logical")
    if not isinstance(old_host, str) or not isinstance(old_logical, str):
        return False
    old_canonical = canonical_transcript(Path(old_logical), old_host)
    source = transcript_stamp(canonical)
    return (
        source is not None
        and entry.get("session") == file_stamp(session)
        and old_canonical == canonical
        and entry.get("source") == source[0]
        and entry.get("stamp") == source[1]
        and entry.get("updated_at") == updated_at
    )
