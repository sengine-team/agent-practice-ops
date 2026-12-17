"""Read transcript documents and locate the matching activity source."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from agent_ops.transcript_archive import (
    grok_activity_path,
    logical_path,
    read_archive,
    read_text,
    resolve_source,
)
from agent_ops.usage_event_fields import is_object, object_mapping, text_value
from agent_ops.usage_events import decode_activity

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from agent_ops.usage_events import Activity


def decode_records[T](lines: Iterable[str], load: Callable[[str], T | None]) -> list[T]:
    """Decode either a complete JSON document or individual JSONL records."""
    raw = list(lines)
    first = next((line for line in raw if line.strip()), "")
    if first and load(first) is None and (whole := load("\n".join(raw))) is not None:
        return [whole]
    return [obj for line in raw if (obj := load(line)) is not None]


def read_activity(host: str, path: Path) -> Activity | None:
    """Read the activity source when present, independently of stored token totals."""
    source = grok_activity_path(path) if host == "grok" else path
    if host == "grok" and source.name == "usage.json":
        return None
    text = read_text(source)
    if text is None:
        return None
    lines = text.splitlines()
    for line in lines:
        if line.strip():
            break
    else:
        return decode_activity(host, ())
    records = decode_records(lines, _load_activity_record)
    return decode_activity(host, records) if records else None


def _load_activity_record(text: str) -> Mapping[str, object] | None:
    try:
        raw: object = json.loads(text)
    except ValueError:
        return None
    return raw if is_object(raw) else None


def _read_record_prefix(path: Path, limit: int) -> bytes:
    live = logical_path(path)
    source = resolve_source(live)
    if source != live:
        with read_archive(source) as stream:
            raw = stream.read(limit + 1)
        # The decoder can verify the archive only when the bounded read reaches EOF.
        return raw if len(raw) <= limit else b""
    if not live.is_file():
        return b""
    with live.open("rb") as stream:
        return stream.read(limit + 1)


def bounded_records(path: Path) -> tuple[list[Mapping[str, object]], bool]:
    """Read up to 4 MiB of records, indicating incomplete or invalid input."""
    limit = 4 * 1024 * 1024
    try:
        raw = _read_record_prefix(path, limit)
    except OSError:
        return [], True
    partial = len(raw) > limit
    if partial:
        raw = raw[:limit].rpartition(b"\n")[0]
    document = raw.decode("utf-8", errors="replace")
    if not partial and (whole := _load_activity_record(document)) is not None:
        return [whole], False
    lines = [line for line in document.splitlines() if line.strip()]
    records = [
        obj for line in lines if (obj := _load_activity_record(line)) is not None
    ]
    return records, partial or not records or len(lines) != len(records)


def claude_child_path(parent: Path, agent_id: str) -> Path | None:
    """Resolve a native Claude child ID underneath this session's subagents."""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", agent_id) is None:
        return None
    try:
        live = logical_path(parent)
        session = live.parent.resolve() / live.stem
        candidate = session / "subagents" / f"agent-{agent_id}.jsonl"
        return candidate if candidate.resolve() == candidate else None
    except (OSError, RuntimeError):
        return None


def claude_child_records(
    path: Path,
) -> tuple[tuple[str, ...], list[Mapping[str, object]], bool]:
    records, partial = bounded_records(path)
    models = {
        model
        for row in records
        if row.get("type") == "assistant"
        and (model := text_value(object_mapping(row.get("message")).get("model")))
        and model != "synthetic"
    }
    return tuple(sorted(models)), records, partial
