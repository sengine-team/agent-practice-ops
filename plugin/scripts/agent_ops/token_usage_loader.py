"""Loading and live refreshing of recorded session token telemetry."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, paths, runs
from agent_ops.token_usage_codec import decode_binding, decode_session, read_json_obj
from agent_ops.token_usage_parsers import parse_transcript, resolve_transcript_file
from agent_ops.token_usage_render import render_markdown_section
from agent_ops.token_usage_report import UsageReport, scoped_report
from agent_ops.token_usage_store import record_from_parsed
from agent_ops.token_usage_types import (
    SessionRecord,
    TranscriptBinding,
    session_key_for,
    usage_root,
)
from agent_ops.transcript_archive import has_source, resolve_source

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def _file_mtime(path: Path, fallback: float = 0.0) -> float:
    try:
        source = resolve_source(path)
        return source.stat().st_mtime if source.is_file() else fallback
    except OSError:
        return fallback


def refresh_session(rec: SessionRecord) -> SessionRecord:
    tp = resolve_transcript_file(Path(rec.transcript_path), rec.host)
    if str(tp) != rec.transcript_path:
        host = "grok" if "/.grok/" in str(tp).lower() else rec.host
        rec = replace(
            rec,
            host=host,
            transcript_path=str(tp),
            session_key=session_key_for(host, str(tp)),
        )
    mtime = _file_mtime(tp)
    cold = resolve_source(tp) != tp
    if mtime <= rec.updated_at and not cold:
        return rec
    parsed = parse_transcript(tp, host=rec.host)
    if mtime <= rec.updated_at:
        return rec
    if parsed.turn_count == 0:
        return rec
    host = parsed.host if parsed.host != "unknown" else rec.host
    return replace(
        rec,
        host=host,
        model=parsed.model or rec.model,
        transcript_path=parsed.transcript_path,
        session_key=session_key_for(host, parsed.transcript_path),
        updated_at=max(mtime, parsed.ended_at or 0.0),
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
                    updated_at=_file_mtime(Path(raw_path)),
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
    stamp = max(binding.updated_at, _file_mtime(tp, now), parsed.ended_at or 0.0)
    return record_from_parsed(binding, parsed, now=stamp)


def _ingest_binding(
    binding: TranscriptBinding, by_key: dict[str, SessionRecord], *, now: float
) -> None:
    record = record_for_binding(binding, now=now)
    if record is not None:
        by_key.setdefault(record.session_key, record)


def _load_direct_transcripts(
    transcripts: Sequence[Path], moment: float
) -> list[SessionRecord]:
    direct: list[SessionRecord] = []
    for path in transcripts:
        parsed = parse_transcript(path)
        if parsed.turn_count == 0:
            continue
        binding = TranscriptBinding(parsed.host, str(path))
        stamp = parsed.ended_at or _file_mtime(path, moment)
        direct.append(record_from_parsed(binding, parsed, now=stamp))
    return direct


def _load_stored_sessions(state_dir: Path | None) -> dict[str, SessionRecord]:
    by_key: dict[str, SessionRecord] = {}
    folder = usage_root(state_dir) / "sessions"
    if not folder.is_dir():
        return by_key
    for path in sorted(folder.glob("*.json")):
        raw = read_json_obj(path)
        rec = decode_session(raw) if raw is not None else None
        if rec is not None:
            refreshed = refresh_session(rec)
            by_key[refreshed.session_key] = refreshed
    return by_key


def _ingest_stored_bindings(
    by_key: dict[str, SessionRecord], state_dir: Path | None, moment: float
) -> None:
    folder = usage_root(state_dir) / "bindings"
    if folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            raw = read_json_obj(path)
            if raw is not None and (binding := decode_binding(raw)) is not None:
                _ingest_binding(binding, by_key, now=moment)
    for route_binding in route_bindings(state_dir):
        _ingest_binding(route_binding, by_key, now=moment)


def load_session_records(
    cutoff: float | None,
    *,
    state_dir: Path | None = None,
    transcripts: Sequence[Path] = (),
    now: float | None = None,
) -> list[SessionRecord]:
    """Load and refresh recorded session usage records (or parse explicit files)."""
    moment = time.time() if now is None else now
    if transcripts:
        return _load_direct_transcripts(transcripts, moment)
    by_key = _load_stored_sessions(state_dir)
    _ingest_stored_bindings(by_key, state_dir, moment)
    records = [
        rec for rec in by_key.values() if cutoff is None or rec.updated_at >= cutoff
    ]
    records.sort(key=lambda r: (r.updated_at, r.session_key), reverse=True)
    return records


def append_division_digests(
    loaded: Mapping[str, divisions.Division], report: UsageReport
) -> None:
    """Append division-scoped token telemetry sections to ``garden/divisions/*.md``."""
    out_dir = divisions.state_path() / "garden" / "divisions"
    for div in loaded.values():
        div_report = scoped_report(
            report, set(divisions_match.descendant_names(div.name, loaded))
        )
        section = render_markdown_section(div_report)
        dest = out_dir / f"{div.name}.md"
        if section and dest.is_file():
            existing = dest.read_text(encoding="utf-8")
            runs.atomic_write(dest, f"{existing.rstrip()}\n\n{section}")
