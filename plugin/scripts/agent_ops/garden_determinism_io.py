"""Bounded transcript file I/O and sibling path resolution for determinism audits."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_types import JsonObj, decode_object
from agent_ops.transcript_archive import (
    has_source,
    logical_path,
    read_archive_edges,
    resolve_source,
)
from agent_ops.usage_events_io import grok_activity_path

if TYPE_CHECKING:
    from collections.abc import Iterable

GAP_MARKER_KEY = "__agent_ops_gap__"
_GAP_LINE = '{"__agent_ops_gap__":true}'
_MAX_READ_BYTES = 2 * 1024 * 1024
_HEAD_BYTES = 256 * 1024
_MAX_LINES = 4000
_HEAD_LINES = 200
_TAIL_LINES = _MAX_LINES - _HEAD_LINES


def resolve_activity_path(transcript_path: str, host: str = "") -> Path:
    """Resolve compact/event transcript siblings for activity extraction."""
    path = logical_path(Path(transcript_path))
    kind = host.strip().lower()
    is_grok = kind == "grok" or "/.grok/" in transcript_path.lower()
    if is_grok and path.name in ("usage.json", "events.jsonl"):
        return grok_activity_path(path)
    if path.name == "transcript_full.jsonl":
        compact = path.with_name("transcript.jsonl")
        if has_source(compact):
            return compact
    return path


def _line_limit(text: str) -> list[str]:
    lines = text.splitlines()
    if len(lines) <= _MAX_LINES:
        return lines
    return [*lines[:_HEAD_LINES], _GAP_LINE, *lines[-_TAIL_LINES:]]


def _with_gap(head: bytes, tail: bytes) -> list[str]:
    head_lines = head.decode("utf-8", errors="replace").splitlines()[:-1][:_HEAD_LINES]
    tail_lines = tail.decode("utf-8", errors="replace").splitlines()[1:][-_TAIL_LINES:]
    return [*head_lines, _GAP_LINE, *tail_lines]


def _bounded_archive(source: Path, tail_size: int) -> list[str]:
    head, tail, size = read_archive_edges(
        source, head_size=_HEAD_BYTES, tail_size=tail_size
    )
    if size <= _MAX_READ_BYTES:
        return _line_limit((head + tail).decode("utf-8", errors="replace"))
    return _with_gap(head, tail)


def read_bounded_lines(path: Path) -> list[str]:
    """Read bounded UTF-8 lines, marking any truncation gap between head and tail."""
    logical = logical_path(path)
    tail_size = _MAX_READ_BYTES - _HEAD_BYTES
    try:
        size = logical.stat().st_size
        if size <= _MAX_READ_BYTES:
            return _line_limit(logical.read_text(encoding="utf-8", errors="replace"))
        with logical.open("rb") as handle:
            head = handle.read(_HEAD_BYTES)
            _ = handle.seek(max(_HEAD_BYTES, size - tail_size))
            tail = handle.read(tail_size)
    except OSError:
        source = resolve_source(logical)
        return _bounded_archive(source, tail_size) if source != logical else []
    return _with_gap(head, tail)


def decode_lines(lines: Iterable[str]) -> list[JsonObj]:
    """Decode JSONL lines into ``JsonObj`` records, ignoring malformed lines."""
    return [obj for line in lines if (obj := decode_object(line)) is not None]
