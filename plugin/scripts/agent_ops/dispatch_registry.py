"""One immutable dispatch index per process, invalidated by the registry generation."""

from __future__ import annotations

import json
import os
import stat
import time
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, final

from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

_LIMIT = 4 * 1024 * 1024
type Generation = tuple[int, int, int, int, int]


def _generation(info: os.stat_result) -> Generation:
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("nonregular dispatch registry")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class Snapshot[T]:
    path: Path
    generation: Generation
    records: tuple[T, ...]
    by_id: Mapping[str, T]
    lifecycle: Mapping[str, tuple[object, object]]
    valid_rows: bool


def _read_rows(path: Path, generation: Generation) -> list[object]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if _generation(os.fstat(fd)) != generation:
            raise ValueError("registry replaced before read")
        raw = stream.read(generation[2] + 1)
        if len(raw) != generation[2] or _generation(os.fstat(fd)) != generation:
            raise ValueError("registry changed during read")
    rows: object = json.loads(raw.decode(), object_pairs_hook=JsonObject)
    if not is_list(rows):
        raise ValueError("invalid registry")
    return rows


@final
class Registry[T]:
    def __init__(self, decode: Callable[[JsonObject], T | None]) -> None:
        self.decode = decode
        self.last: Snapshot[T] | None = None

    def _build(self, path: Path, generation: Generation) -> Snapshot[T]:
        rows = _read_rows(path, generation)
        decoded: list[T] = []
        by_id: dict[str, T] = {}
        states: dict[str, tuple[object, object]] = {}
        valid = True
        for row in rows:
            if not isinstance(row, JsonObject):
                valid = False
                continue
            key = row.get("dispatch_id")
            if isinstance(key, str):
                states[key] = (
                    (None, None)
                    if key in states
                    else (row.get("worktree"), row.get("status"))
                )
            item = self.decode(row)
            if item is not None:
                decoded.append(item)
                if isinstance(key, str):
                    _ = by_id.setdefault(key, item)
        return Snapshot(
            path,
            generation,
            tuple(decoded),
            MappingProxyType(by_id),
            MappingProxyType(states),
            valid,
        )

    def snapshot(self, path: Path, *, deadline: float | None = None) -> Snapshot[T]:
        if deadline is not None and time.monotonic() >= deadline:
            raise ValueError("expired observer deadline")
        generation = _generation(path.lstat())
        if deadline is not None and (
            generation[2] > _LIMIT or time.monotonic() >= deadline
        ):
            raise ValueError("registry exceeds observer budget")
        hit = self.last
        if hit is None or hit.path != path or hit.generation != generation:
            hit = self._build(path, generation)
            if _generation(path.lstat()) != generation:
                raise ValueError("registry changed while indexing")
            if generation[2] <= _LIMIT:
                self.last = hit
        if deadline is not None and (
            not hit.valid_rows or time.monotonic() >= deadline
        ):
            raise ValueError("invalid or late registry")
        return hit

    def lifecycle(
        self, path: Path, dispatch: str, worktree: str, deadline: float
    ) -> str:
        try:
            current = self.snapshot(path, deadline=deadline)
        except (OSError, ValueError, RecursionError, OverflowError):
            return "unknown"
        root, status = current.lifecycle.get(dispatch, (None, None))
        if root != worktree:
            return "unknown"
        if status in ("merged", "conflict", "failed", "reaped", "returned", "reverted"):
            return "inactive"
        return "active" if status == "active" else "unknown"
