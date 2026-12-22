"""Token usage refresh."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import paths
from agent_ops.token_usage_parsers import parse_transcript, resolve_transcript_file
from agent_ops.token_usage_store import record_from_parsed
from agent_ops.token_usage_types import (
    SessionRecord,
    TranscriptBinding,
    session_key_for,
)
from agent_ops.transcript_archive import has_source, resolve_source

if TYPE_CHECKING:
    from agent_ops.token_usage_freshness import Freshness
    from agent_ops.token_usage_types import ParsedTranscript


def file_mtime(path: Path, fallback: float = 0.0) -> float:
    try:
        source = resolve_source(path)
        return source.stat().st_mtime if source.is_file() else fallback
    except OSError:
        return fallback


def _resolved_record(rec: SessionRecord, tp: Path) -> SessionRecord:
    if str(tp) != rec.transcript_path:
        host = "grok" if "/.grok/" in str(tp).lower() else rec.host
        rec = replace(
            rec,
            host=host,
            transcript_path=str(tp),
            session_key=session_key_for(host, str(tp)),
        )
    return rec


def refresh_session(
    rec: SessionRecord,
    freshness: Freshness | None = None,
    session_path: Path | None = None,
) -> SessionRecord:
    original = Path(rec.transcript_path)
    tp = resolve_transcript_file(original, rec.host)
    rec = _resolved_record(rec, tp)
    if (
        freshness is not None
        and session_path is not None
        and freshness.current(session_path, tp, rec)
    ):
        return rec
    before = None if freshness is None else freshness.source(tp)
    mtime = file_mtime(tp)
    cold = resolve_source(tp) != tp
    source_changed = (
        freshness is not None
        and session_path is not None
        and freshness.known(session_path)
    )
    unchanged = mtime <= rec.updated_at and not source_changed
    refreshed = rec
    if cold or not unchanged:
        parsed = parse_transcript(tp, host=rec.host)
        if not parsed.turn_count:
            return rec
        if not unchanged:
            refreshed = _refreshed_record(rec, parsed, mtime)
    if freshness is not None and session_path is not None:
        # A refreshed result is not necessarily what is stored on disk. Only
        # its timestamp can be reused for a window that excludes this session.
        freshness.remember(
            (session_path, original), refreshed, before, derived=refreshed != rec
        )
    return refreshed


def _refreshed_record(
    rec: SessionRecord, parsed: ParsedTranscript, mtime: float
) -> SessionRecord:
    host = parsed.host if parsed.host != "unknown" else rec.host
    return replace(
        rec,
        host=host,
        model=parsed.model or rec.model,
        transcript_path=parsed.transcript_path,
        session_key=session_key_for(host, parsed.transcript_path),
        updated_at=max(rec.updated_at, mtime, parsed.ended_at or 0.0),
        turn_count=parsed.turn_count,
        model_calls=parsed.model_calls,
        cumulative=parsed.cumulative,
        turns=parsed.turns,
    )


def route_bindings(state_dir: Path | None) -> list[TranscriptBinding]:
    root = paths.state_dir() if state_dir is None else state_dir
    folder = root / "transcripts"
    if not folder.is_dir():
        return []
    out: list[TranscriptBinding] = []
    for ptr in sorted(folder.glob("*.path")):
        try:
            raw_path = ptr.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if raw_path:
            out.append(
                TranscriptBinding(
                    "",
                    raw_path,
                    ptr.stem,
                    mode="route",
                    updated_at=file_mtime(Path(raw_path)),
                )
            )
    return out


def record_for_binding(
    binding: TranscriptBinding, *, now: float
) -> SessionRecord | None:
    tp = resolve_transcript_file(Path(binding.transcript_path), binding.host)
    if not has_source(tp):
        return None
    parsed = parse_transcript(tp, host=binding.host)
    if parsed.turn_count == 0:
        return None
    stamp = max(binding.updated_at, file_mtime(tp, now), parsed.ended_at or 0.0)
    return record_from_parsed(binding, parsed, now=stamp)
