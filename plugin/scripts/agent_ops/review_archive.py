"""Bounded, generation-checked reuse for archived review ledgers."""

from __future__ import annotations

import stat
from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock
from typing import TYPE_CHECKING, TypedDict, Unpack, final

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

type Stamp = tuple[int, int, int, int, int, int, int, int, int, int]


def _stamp(path: Path) -> Stamp | None:
    """Identify a readable regular file and the link leading to it."""
    try:
        link, target = path.lstat(), path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(target.st_mode):
        return None
    return (
        link.st_dev,
        link.st_ino,
        link.st_size,
        link.st_mtime_ns,
        link.st_ctime_ns,
        target.st_dev,
        target.st_ino,
        target.st_size,
        target.st_mtime_ns,
        target.st_ctime_ns,
    )


@dataclass(frozen=True)
class _Entry[T]:
    stamp: Stamp
    values: tuple[T, ...]


class _Limits(TypedDict, total=False):
    file_bytes: int
    total_bytes: int
    entries: int
    items: int


@final
class ArchiveCache[T]:
    """Keep small, verified archive projections in a bounded process-local LRU."""

    def __init__(
        self,
        load: Callable[[Path], tuple[T, ...] | None],
        **limits: Unpack[_Limits],
    ) -> None:
        if unknown := limits.keys() - _Limits.__annotations__.keys():
            raise TypeError(f"Unexpected archive limits: {sorted(unknown)}")
        self._load = load
        self._file_bytes = limits.get("file_bytes", 8 * 1024 * 1024)
        self._total_bytes = limits.get("total_bytes", 16 * 1024 * 1024)
        self._entries_limit = limits.get("entries", 64)
        self._items_limit = limits.get("items", 50_000)
        self._entries: OrderedDict[Path, _Entry[T]] = OrderedDict()
        self._bytes = 0
        self._items = 0
        self._lock = RLock()

    def _discard(self, path: Path) -> None:
        if entry := self._entries.pop(path, None):
            self._bytes -= entry.stamp[7]
            self._items -= len(entry.values)

    def _remember(self, path: Path, entry: _Entry[T]) -> None:
        self._discard(path)
        self._entries[path] = entry
        self._bytes += entry.stamp[7]
        self._items += len(entry.values)
        while (
            len(self._entries) > self._entries_limit
            or self._bytes > self._total_bytes
            or self._items > self._items_limit
        ):
            _, old = self._entries.popitem(last=False)
            self._bytes -= old.stamp[7]
            self._items -= len(old.values)

    def rows(self, path: Path) -> list[T]:
        """Load once per file generation, returning fresh list ownership every time."""
        before = _stamp(path)
        if before is None:
            with self._lock:
                self._discard(path)
            return []
        if before[7] > self._file_bytes:
            with self._lock:
                self._discard(path)
            return list(self._load(path) or ())
        with self._lock:
            if entry := self._entries.get(path):
                if entry.stamp == before:
                    self._entries.move_to_end(path)
                    return list(entry.values)
                self._discard(path)
        values = self._load(path)
        if values is not None and before == _stamp(path):
            with self._lock:
                self._remember(path, _Entry(before, values))
        return list(values or ())
