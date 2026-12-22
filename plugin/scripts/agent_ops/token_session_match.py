"""Token session match."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING

from agent_ops.token_usage_codec import (
    decode_session,
    decode_session_binding,
    read_json_obj,
)
from agent_ops.token_usage_types import (
    SessionRecord,
    usage_root,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@dataclass(frozen=True)
class _SessionMeta:
    """The small portion of a stored session needed for attribution routing."""

    session_id: str
    run_id: str
    unit_id: str
    updated_at: float


@dataclass(frozen=True)
class _CachedSessionMeta:
    """A session routing record paired with its durable file generation."""

    stamp: tuple[int, int, int, int, int]
    meta: _SessionMeta


_META_CACHE_LIMIT = 2048

_meta_lock = Lock()

session_meta_cache: OrderedDict[Path, _CachedSessionMeta] = OrderedDict()


def _matches_target(
    rec: SessionRecord | _SessionMeta, run_id: str, unit_id: str, sid_set: set[str]
) -> bool:
    if rec.session_id in sid_set:
        return True
    return (
        bool(run_id)
        and rec.run_id == run_id
        and (not unit_id or rec.unit_id == unit_id)
    )


def _session_stamp(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _session_metadata(path: Path) -> _SessionMeta | None:
    """Read routing metadata once per unchanged session generation.

    Attribution frequently walks the complete session directory.  The cache keeps
    those walks from repeatedly parsing old records, and deliberately excludes
    the potentially large ``turns`` array from its routing representation.
    """
    stamp = _session_stamp(path)
    with _meta_lock:
        if stamp is None:
            _ = session_meta_cache.pop(path, None)
            return None
        cached = session_meta_cache.get(path)
        if cached is not None and cached.stamp == stamp:
            session_meta_cache.move_to_end(path)
            return cached.meta
    binding = decode_session_binding(read_json_obj(path))
    if binding is None:
        return None
    meta = _SessionMeta(
        binding.session_id, binding.run_id, binding.unit_id, binding.updated_at
    )
    with _meta_lock:
        session_meta_cache[path] = _CachedSessionMeta(stamp, meta)
        session_meta_cache.move_to_end(path)
        if len(session_meta_cache) > _META_CACHE_LIMIT:
            _ = session_meta_cache.popitem(last=False)
    return meta


def find_session(
    run_id: str, unit_id: str, sessions: Sequence[str], state_dir: Path | None
) -> SessionRecord | None:
    folder = usage_root(state_dir) / "sessions"
    if not folder.is_dir():
        return None
    sid_set = set(sessions) - {""}
    matches: list[tuple[float, Path]] = []
    for path in sorted(folder.glob("*.json")):
        meta = _session_metadata(path)
        if meta is None or not _matches_target(meta, run_id, unit_id, sid_set):
            continue
        matches.append((meta.updated_at, path))
    for _updated_at, path in sorted(matches, key=lambda item: item[0], reverse=True):
        raw = read_json_obj(path)
        rec = decode_session(raw) if raw is not None else None
        if rec is not None and _matches_target(rec, run_id, unit_id, sid_set):
            return rec
    return None
