"""Dashboard stored sessions."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, final

from agent_ops import token_usage_loader
from agent_ops.token_usage_codec import (
    decode_session,
    decode_session_binding,
    read_json_obj,
)
from agent_ops.token_usage_parsers import resolve_transcript_file
from agent_ops.token_usage_types import SessionRecord, TranscriptBinding, usage_root
from agent_ops.transcript_archive import grok_activity_path, logical_path, source_stamp

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@dataclass(frozen=True)
class Candidate:
    source_key: str
    lookup_key: str
    stamp: str
    changed_at: float | None
    reread_transcript: bool
    load: Callable[[], SessionRecord | None]


@dataclass(frozen=True)
class CandidateInputs:
    host: str
    transcript_path: str
    identity: tuple[object, ...]
    metadata_stamps: tuple[tuple[int, ...], ...]
    updated_at: float
    reread_transcript: bool
    load: Callable[[], SessionRecord | None]


@dataclass(frozen=True)
class _StoredSessionMeta:
    """A stored-session projection that omits the potentially large turn array."""

    host: str
    transcript_path: str
    updated_at: float
    identity: str


@dataclass(frozen=True)
class _CacheEntry[T]:
    """One generation-bound value kept only for dashboard refresh reuse."""

    stamp: tuple[int, ...]
    value: T


@final
class GenerationCache[T]:
    """Bounded LRU for small metadata derived from an unchanged state file."""

    def __init__(self, limit: int = 512) -> None:
        self._limit = limit
        self._entries: OrderedDict[Path, _CacheEntry[T]] = OrderedDict()
        self._lock = RLock()

    def get(self, path: Path, stamp: tuple[int, ...]) -> T | None:
        with self._lock:
            entry = self._entries.get(path)
            if entry is None or entry.stamp != stamp:
                return None
            self._entries.move_to_end(path)
            return entry.value

    def put(self, path: Path, stamp: tuple[int, ...], value: T) -> None:
        if not stamp:
            return
        with self._lock:
            self._entries[path] = _CacheEntry(stamp, value)
            self._entries.move_to_end(path)
            while len(self._entries) > self._limit:
                self._entries.popitem(last=False)


_stored_session_cache: GenerationCache[_StoredSessionMeta] = GenerationCache()


def stored_candidates(root: Path) -> Iterator[Candidate]:
    folder = usage_root(root) / "sessions"
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json")):
        metadata_stamp = source_stamp(path)
        if meta := _stored_session_cache.get(path, metadata_stamp):
            yield _stored_candidate(meta, path, metadata_stamp)
            continue
        raw = read_json_obj(path)
        meta = _stored_session_meta(decode_session_binding(raw), metadata_stamp)
        if meta is not None:
            _stored_session_cache.put(
                path,
                metadata_stamp,
                meta,
            )
            yield _stored_candidate(meta, path, metadata_stamp)


def _stored_candidate(
    meta: _StoredSessionMeta, path: Path, metadata_stamp: tuple[int, ...]
) -> Candidate:
    return session_candidate(
        CandidateInputs(
            meta.host,
            meta.transcript_path,
            (meta.identity,),
            (metadata_stamp,),
            meta.updated_at,
            True,
            lambda path=path: _load_stored_session(path),
        )
    )


def _stored_session_meta(
    binding: TranscriptBinding | None, metadata_stamp: tuple[int, ...]
) -> _StoredSessionMeta | None:
    if binding is None:
        return None
    return _StoredSessionMeta(
        binding.host or "unknown",
        binding.transcript_path,
        binding.updated_at,
        _key("stored-session-v1", metadata_stamp),
    )


def _load_stored_session(path: Path) -> SessionRecord | None:
    raw = read_json_obj(path)
    record = decode_session(raw) if raw is not None else None
    return token_usage_loader.refresh_session(record) if record is not None else None


def session_candidate(inputs: CandidateInputs) -> Candidate:
    resolved = resolve_transcript_file(Path(inputs.transcript_path), inputs.host)
    logical = logical_path(resolved)
    source = source_stamp(logical)
    activity = (
        source_stamp(grok_activity_path(logical)) if inputs.host == "grok" else ()
    )
    source_key = _key("source", inputs.host, str(logical))
    lookup_key = _key("lookup-v1", inputs.host, str(logical), inputs.identity)
    return Candidate(
        source_key,
        lookup_key,
        _key("stamp-v1", source, activity, inputs.metadata_stamps, inputs.identity),
        _changed_at(inputs.updated_at, source, activity, inputs.metadata_stamps),
        inputs.reread_transcript,
        inputs.load,
    )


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


def _key(*values: object) -> str:
    return sha256(repr(values).encode()).hexdigest()
