"""Read transcript documents and locate the matching activity source."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops.transcript_archive import has_source, logical_path, read_text
from agent_ops.usage_event_fields import is_object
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


def grok_activity_path(path: Path) -> Path:
    """Find the activity stream next to a Grok usage or events file."""
    path = logical_path(path)
    if path.name not in ("usage.json", "events.jsonl"):
        return path
    candidates = [path.with_name("updates.jsonl")]
    agent_host = next((p for p in path.parents if p.name == "agent-host"), None)
    if agent_host is not None:
        sid = path.parent.name
        candidates.extend(
            sorted(
                {
                    logical_path(match)
                    for suffix in (".jsonl", ".jsonl.zst")
                    for match in agent_host.glob(
                        f"projects/*/agent-transcripts/{sid}/{sid}{suffix}"
                    )
                }
            )
        )
        candidates.extend(
            root / "agent-transcripts" / sid / f"{sid}.jsonl"
            for root in (agent_host.parent, agent_host)
        )
    return next((candidate for candidate in candidates if has_source(candidate)), path)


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
