"""Stamp dashboard inputs before loading transcript contents."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING, Protocol

from agent_ops import token_usage_loader
from agent_ops.dashboard_index_facts import facts
from agent_ops.token_usage_codec import (
    decode_binding,
    read_json_obj,
)
from agent_ops.token_usage_types import TranscriptBinding, usage_root
from agent_ops.transcript_archive import source_stamp

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path

    from agent_ops.dashboard_index_types import UsageFact


from agent_ops.dashboard_stored_sessions import Candidate as _Candidate
from agent_ops.dashboard_stored_sessions import CandidateInputs as _CandidateInputs
from agent_ops.dashboard_stored_sessions import GenerationCache as _GenerationCache
from agent_ops.dashboard_stored_sessions import session_candidate as _candidate
from agent_ops.dashboard_stored_sessions import stored_candidates as _stored_candidates


@dataclass(frozen=True)
class FactCheckpoint:
    """The persisted result of parsing one logical dashboard source."""

    source_id: str
    stamp: str


class CheckpointReader(Protocol):
    """Read the durable source stamp without opening its transcript."""

    def fact_checkpoints(
        self, lookup_keys: Iterable[str]
    ) -> Mapping[str, FactCheckpoint]: ...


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

    changed: Iterable[RefreshSource]
    seen: set[str]


@dataclass(frozen=True)
class ScanContext:
    """Inputs shared by the pre-parse skip decision."""

    checkpoints: CheckpointReader
    cutoff: float
    now: float


_binding_cache: _GenerationCache[TranscriptBinding] = _GenerationCache()
_route_cache: _GenerationCache[str] = _GenerationCache()


def scan_sources(root: Path, context: ScanContext) -> ScanResult:
    """Load only sources whose persisted stamp cannot safely be reused."""
    seen: set[str] = set()
    candidates = tuple(_deduplicated_candidates(root, context.now, context.cutoff))
    checkpoints = context.checkpoints.fact_checkpoints(
        candidate.lookup_key for candidate in candidates
    )

    def changed() -> Iterator[RefreshSource]:
        for candidate in candidates:
            checkpoint = checkpoints.get(candidate.lookup_key)
            if checkpoint is not None and checkpoint.stamp == candidate.stamp:
                seen.add(checkpoint.source_id)
                continue
            record = candidate.load()
            if record is None or not _within_window(candidate, context.cutoff):
                continue
            seen.add(record.session_key)
            yield RefreshSource(
                record.session_key,
                facts(record, reread_transcript=candidate.reread_transcript),
                candidate.lookup_key,
                candidate.stamp,
            )

    return ScanResult(changed(), seen)


def _deduplicated_candidates(
    root: Path, now: float, cutoff: float
) -> Iterator[_Candidate]:
    known: set[str] = set()
    for candidate in chain(_stored_candidates(root), _binding_candidates(root, now)):
        if _within_window(candidate, cutoff) and candidate.source_key not in known:
            known.add(candidate.source_key)
            yield candidate


def _binding_candidates(root: Path, now: float) -> Iterator[_Candidate]:
    folder = usage_root(root) / "bindings"
    if folder.is_dir():
        yield from _file_bindings(folder, now)
    routes = usage_root(root).parent / "transcripts"
    if routes.is_dir():
        yield from _route_bindings(routes, now)


def _file_bindings(folder: Path, now: float) -> Iterator[_Candidate]:
    for path in sorted(folder.glob("*.json")):
        metadata_stamp = source_stamp(path)
        binding = _binding_cache.get(path, metadata_stamp)
        if binding is None:
            raw = read_json_obj(path)
            binding = decode_binding(raw) if raw is not None else None
            if binding is not None:
                _binding_cache.put(path, metadata_stamp, binding)
        if binding is not None:
            yield _binding_candidate(binding, (metadata_stamp,), now)


def _route_bindings(folder: Path, now: float) -> Iterator[_Candidate]:
    for path in sorted(folder.glob("*.path")):
        metadata_stamp = source_stamp(path)
        transcript_path = _route_cache.get(path, metadata_stamp)
        if transcript_path is None:
            try:
                transcript_path = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            _route_cache.put(path, metadata_stamp, transcript_path)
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


def _within_window(candidate: _Candidate, cutoff: float) -> bool:
    return candidate.changed_at is None or candidate.changed_at >= cutoff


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


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime_ns / 1_000_000_000
    except OSError:
        return 0.0
