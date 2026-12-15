"""Bounded transcript file I/O and sibling path resolution for determinism audits."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.garden_determinism_types import JsonObj, decode_object

if TYPE_CHECKING:
    from collections.abc import Iterable

GAP_MARKER_KEY = "__agent_ops_gap__"
_GAP_LINE = '{"__agent_ops_gap__":true}'
_MAX_READ_BYTES = 2 * 1024 * 1024
_HEAD_BYTES = 256 * 1024
_MAX_LINES = 4000
_HEAD_LINES = 200
_TAIL_LINES = _MAX_LINES - _HEAD_LINES


def _grok_activity_candidates(path: Path) -> list[Path]:
    candidates = [path.with_name("updates.jsonl")]
    agent_host = next((p for p in path.parents if p.name == "agent-host"), None)
    sid = path.parent.name
    if agent_host is not None and sid:
        candidates.extend(
            sorted(agent_host.glob(f"projects/*/agent-transcripts/{sid}/{sid}.jsonl"))
        )
        candidates.append(
            agent_host.parent / "agent-transcripts" / sid / f"{sid}.jsonl"
        )
        candidates.append(agent_host / "agent-transcripts" / sid / f"{sid}.jsonl")
    return candidates


def resolve_activity_path(transcript_path: str, host: str = "") -> Path:
    """Resolve compact/event transcript siblings for activity extraction."""
    path = Path(transcript_path)
    kind = host.strip().lower()
    is_grok = kind == "grok" or "/.grok/" in transcript_path.lower()
    if is_grok and path.name in ("usage.json", "events.jsonl"):
        return next((c for c in _grok_activity_candidates(path) if c.is_file()), path)
    if path.name == "transcript_full.jsonl":
        compact = path.with_name("transcript.jsonl")
        if compact.is_file():
            return compact
    return path


def read_bounded_lines(path: Path) -> list[str]:
    """Read bounded UTF-8 lines, marking any truncation gap between head and tail."""
    try:
        size = path.stat().st_size
        if size <= _MAX_READ_BYTES:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) <= _MAX_LINES:
                return lines
            return [*lines[:_HEAD_LINES], _GAP_LINE, *lines[-_TAIL_LINES:]]
        tail_bytes = _MAX_READ_BYTES - _HEAD_BYTES
        with path.open("rb") as handle:
            head = handle.read(_HEAD_BYTES).decode("utf-8", errors="replace")
            _ = handle.seek(max(_HEAD_BYTES, size - tail_bytes))
            tail = handle.read(tail_bytes).decode("utf-8", errors="replace")
    except OSError:
        return []
    head_lines = head.splitlines()[:-1][:_HEAD_LINES]
    tail_lines = tail.splitlines()[1:][-_TAIL_LINES:]
    return [*head_lines, _GAP_LINE, *tail_lines]


def decode_lines(lines: Iterable[str]) -> list[JsonObj]:
    """Decode JSONL lines into ``JsonObj`` records, ignoring malformed lines."""
    return [obj for line in lines if (obj := decode_object(line)) is not None]
