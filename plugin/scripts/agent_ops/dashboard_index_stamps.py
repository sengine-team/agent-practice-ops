"""Stamp dashboard inputs before loading transcript contents."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import token_usage_loader
from agent_ops.dashboard_index_facts import facts
from agent_ops.token_usage_codec import decode_binding, decode_session, read_json_obj
from agent_ops.token_usage_parsers import resolve_transcript_file
from agent_ops.token_usage_types import SessionRecord, TranscriptBinding, usage_root
from agent_ops.transcript_archive import grok_activity_path, logical_path, source_stamp

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from agent_ops.dashboard_index_types import UsageFact


@dataclass(frozen=True)
class FactCheckpoint:
    """The persisted result of parsing one logical dashboard source."""

    source_id: str
    stamp: str


class CheckpointReader(Protocol):
    """Read the durable source stamp without opening its transcript."""

    def fact_checkpoint(self, lookup_key: str) -> FactCheckpoint | None: ...


@dataclass(frozen=True)
class RefreshSource:
    """Facts and durable stamp to publish for one changed logical source."""

    source_id: str
    facts: Iterable[UsageFact]
    lookup_key: str
    stamp: str


@dataclass(frozen=True)
class ScanResult:
    """Changed sources and all source IDs retained by the current refresh."""

    changed: tuple[RefreshSource, ...]
    seen: frozenset[str]


@dataclass(frozen=True)
class ScanContext:
    """Inputs shared by the pre-parse skip decision."""

    checkpoints: CheckpointReader
    cutoff: float
    now: float


@dataclass(frozen=True)
class _Candidate:
    source_key: str
    lookup_key: str
    stamp: str
    changed_at: float | None
    reread_transcript: bool
    load: Callable[[], SessionRecord | None]


@dataclass(frozen=True)
class _CandidateInputs:
    host: str
    transcript_path: str
    identity: tuple[object, ...]
    metadata_stamps: tuple[tuple[int, ...], ...]
    updated_at: float
    reread_transcript: bool
    load: Callable[[], SessionRecord | None]


def scan_sources(root: Path, context: ScanContext) -> ScanResult:
    """Load only sources whose persisted stamp cannot safely be reused."""
    changed: list[RefreshSource] = []
    seen: set[str] = set()
    for candidate in _deduplicated_candidates(root, context.now, context.cutoff):
        checkpoint = context.checkpoints.fact_checkpoint(candidate.lookup_key)
        if checkpoint is not None and checkpoint.stamp == candidate.stamp:
            seen.add(checkpoint.source_id)
            continue
        record = candidate.load()
        if record is None or not _within_window(candidate, context.cutoff):
            continue
        seen.add(record.session_key)
        changed.append(
            RefreshSource(
                record.session_key,
                facts(record, reread_transcript=candidate.reread_transcript),
                candidate.lookup_key,
                candidate.stamp,
            )
        )
    return ScanResult(tuple(changed), frozenset(seen))


def _deduplicated_candidates(
    root: Path, now: float, cutoff: float
) -> Iterator[_Candidate]:
    known: set[str] = set()
    for candidate in chain(_stored_candidates(root), _binding_candidates(root, now)):
        if _within_window(candidate, cutoff) and candidate.source_key not in known:
            known.add(candidate.source_key)
            yield candidate


def _stored_candidates(root: Path) -> Iterator[_Candidate]:
    folder = usage_root(root) / "sessions"
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        raw = read_json_obj(path)
        record = decode_session(raw) if raw is not None else None
        if record is not None:
            yield _candidate(
                _CandidateInputs(
                    record.host,
                    record.transcript_path,
                    _record_identity(record),
                    (source_stamp(path),),
                    record.updated_at,
                    True,
                    lambda record=record: token_usage_loader.refresh_session(record),
                )
            )


def _binding_candidates(root: Path, now: float) -> Iterator[_Candidate]:
    folder = usage_root(root) / "bindings"
    if folder.is_dir():
        yield from _file_bindings(folder, now)
    routes = usage_root(root).parent / "transcripts"
    if routes.is_dir():
        yield from _route_bindings(routes, now)


def _file_bindings(folder: Path, now: float) -> Iterator[_Candidate]:
    for path in sorted(folder.glob("*.json")):
        raw = read_json_obj(path)
        binding = decode_binding(raw) if raw is not None else None
        if binding is not None:
            yield _binding_candidate(binding, (source_stamp(path),), now)


def _route_bindings(folder: Path, now: float) -> Iterator[_Candidate]:
    for path in sorted(folder.glob("*.path")):
        try:
            transcript_path = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if transcript_path:
            binding = TranscriptBinding(
                "", transcript_path, path.stem, mode="route", updated_at=_mtime(path)
            )
            yield _binding_candidate(binding, (source_stamp(path),), now)


def _binding_candidate(
    binding: TranscriptBinding, metadata_stamps: tuple[tuple[int, ...], ...], now: float
) -> _Candidate:
    return _candidate(
        _CandidateInputs(
            binding.host,
            binding.transcript_path,
            _binding_identity(binding),
            metadata_stamps,
            binding.updated_at,
            False,
            lambda binding=binding: token_usage_loader.record_for_binding(
                binding, now=now
            ),
        )
    )


def _candidate(inputs: _CandidateInputs) -> _Candidate:
    resolved = resolve_transcript_file(Path(inputs.transcript_path), inputs.host)
    logical = logical_path(resolved)
    source = source_stamp(logical)
    activity = (
        source_stamp(grok_activity_path(logical)) if inputs.host == "grok" else ()
    )
    source_key = _key("source", inputs.host, str(logical))
    lookup_key = _key("lookup-v1", inputs.host, str(logical), inputs.identity)
    return _Candidate(
        source_key,
        lookup_key,
        _key("stamp-v1", source, activity, inputs.metadata_stamps, inputs.identity),
        _changed_at(inputs.updated_at, source, activity, inputs.metadata_stamps),
        inputs.reread_transcript,
        inputs.load,
    )


def _within_window(candidate: _Candidate, cutoff: float) -> bool:
    return candidate.changed_at is None or candidate.changed_at >= cutoff


def _changed_at(
    updated_at: float,
    source: tuple[int, ...],
    activity: tuple[int, ...],
    metadata_stamps: tuple[tuple[int, ...], ...],
) -> float | None:
    mtimes = [
        stamp[3] / 1_000_000_000
        for stamp in (source, activity, *metadata_stamps)
        if len(stamp) > 3
    ]
    known = [updated_at, *mtimes]
    return max(known) if known else None


def _record_identity(record: SessionRecord) -> tuple[object, ...]:
    return (
        record.session_key,
        record.host,
        record.model,
        record.transcript_path,
        record.division,
        record.repo,
        record.run_id,
        record.unit_id,
        record.mode,
        record.session_id,
        record.updated_at,
        record.turn_count,
        record.model_calls,
        record.cumulative,
        record.turns,
        record.completed,
        record.completed_kind,
    )


def _binding_identity(binding: TranscriptBinding) -> tuple[object, ...]:
    return (
        binding.host,
        binding.transcript_path,
        binding.division,
        binding.repo,
        binding.run_id,
        binding.unit_id,
        binding.mode,
        binding.session_id,
        binding.updated_at,
    )


def _key(*values: object) -> str:
    return sha256(repr(values).encode()).hexdigest()


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime_ns / 1_000_000_000
    except OSError:
        return 0.0
