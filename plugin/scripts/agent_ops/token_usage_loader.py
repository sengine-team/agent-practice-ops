"""Loading and live refreshing of recorded session token telemetry."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, runs
from agent_ops.token_usage_codec import decode_binding, decode_session, read_json_obj
from agent_ops.token_usage_freshness import Freshness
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

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence


from agent_ops.token_usage_refresh import file_mtime as _file_mtime
from agent_ops.token_usage_refresh import record_for_binding as record_for_binding
from agent_ops.token_usage_refresh import refresh_session as refresh_session
from agent_ops.token_usage_refresh import route_bindings as route_bindings


def _ingest_binding(
    binding: TranscriptBinding,
    by_key: dict[str, SessionRecord],
    *,
    now: float,
) -> None:
    if binding.host:
        target = resolve_transcript_file(Path(binding.transcript_path), binding.host)
        known = by_key.get(session_key_for(binding.host, str(target)))
        if (
            known
            and known.host == binding.host
            and known.transcript_path == str(target)
        ):
            return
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


def _load_stored_sessions(
    state_dir: Path | None,
    freshness: Freshness,
    cutoff: float | None,
    repos: frozenset[str] | None,
) -> dict[str, SessionRecord]:
    by_key: dict[str, SessionRecord] = {}
    folder = usage_root(state_dir) / "sessions"
    if not folder.is_dir():
        return by_key
    for path in sorted(folder.glob("*.json")):
        if cutoff is not None and freshness.old_before(path, cutoff):
            continue
        freshness.begin_read(path)
        raw = read_json_obj(path)
        rec = decode_session(raw) if raw is not None else None
        if rec is not None and (not repos or rec.repo in repos):
            refreshed = refresh_session(rec, freshness, path)
            by_key[refreshed.session_key] = refreshed
    return by_key


def _bindings(
    state_dir: Path | None, repos: frozenset[str] | None
) -> Iterator[TranscriptBinding]:
    folder = usage_root(state_dir) / "bindings"
    if folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            raw = read_json_obj(path)
            if (
                raw is not None
                and (binding := decode_binding(raw)) is not None
                and (not repos or binding.repo in repos)
            ):
                yield binding
    # Route pointers have no repo assignment and cannot match an explicit repo.
    if not repos:
        yield from route_bindings(state_dir)


def _ingest_stored_bindings(
    by_key: dict[str, SessionRecord],
    bindings: Iterator[TranscriptBinding],
    moment: float,
    cutoff: float | None,
    freshness: Freshness,
) -> None:
    for route_binding in bindings:
        if cutoff is not None:
            target = resolve_transcript_file(
                Path(route_binding.transcript_path), route_binding.host
            )
            if freshness.skipped_binding(
                route_binding.host, target, route_binding.updated_at, cutoff
            ):
                continue
        _ingest_binding(route_binding, by_key, now=moment)


def load_session_records(
    cutoff: float | None,
    *,
    state_dir: Path | None = None,
    transcripts: Sequence[Path] = (),
    now: float | None = None,
    preview_repos: tuple[Path, ...] | None = None,
) -> list[SessionRecord]:
    """Preview selected repos (empty means all) without publishing freshness."""
    moment = time.time() if now is None else now
    if transcripts:
        return _load_direct_transcripts(transcripts, moment)
    root = usage_root(state_dir)
    freshness = Freshness(root)
    repos = (
        frozenset(p.name for p in preview_repos) if preview_repos is not None else None
    )
    by_key = _load_stored_sessions(state_dir, freshness, cutoff, repos)
    _ingest_stored_bindings(
        by_key, _bindings(state_dir, repos), moment, cutoff, freshness
    )
    if preview_repos is None:
        freshness.publish()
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
