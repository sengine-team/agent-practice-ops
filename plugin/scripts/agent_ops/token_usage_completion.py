"""Persist completion accounting and deduplicate replayed dispatch publications."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING

from agent_ops import divisions, runs
from agent_ops.jsontypes import loads_object
from agent_ops.token_usage_types import usage_root

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.token_usage_types import SessionRecord


@dataclass
class _CompletionIndex:
    """The completed dispatch IDs observed for one append-only completion log."""

    identity: tuple[int, int] | None = None
    size: int = 0
    mtime_ns: int = 0
    ctime_ns: int = 0
    partial_start: int | None = None
    dispatches: set[str] = field(default_factory=set)

    @staticmethod
    def _completed_dispatch(line: bytes) -> str:
        try:
            row = loads_object(line.decode("utf-8"))
        except UnicodeDecodeError:
            return ""
        if row is None or row.get("completed_kind") != "dispatch":
            return ""
        run_id = row.get("run_id")
        return run_id if isinstance(run_id, str) else ""

    def refresh(self, dest: Path) -> None:
        """Under the completion log lock, read just the newly appended lines."""
        info = dest.stat()
        identity = (info.st_dev, info.st_ino)
        if (
            identity == self.identity
            and info.st_size == self.size
            and info.st_mtime_ns == self.mtime_ns
            and info.st_ctime_ns == self.ctime_ns
        ):
            return
        appended = identity == self.identity and info.st_size > self.size
        start = self.size if self.partial_start is None else self.partial_start
        if not appended:
            self.dispatches.clear()
            start = 0
        self.identity = None  # A failed read must restart from the beginning.
        self.partial_start = None
        with dest.open("rb") as source:
            source.seek(start)
            for line in source:
                if dispatch_id := self._completed_dispatch(line):
                    self.dispatches.add(dispatch_id)
                if not line.endswith(b"\n"):
                    self.partial_start = start
                start += len(line)
        self.identity = identity
        self.size = start
        self.mtime_ns = info.st_mtime_ns
        self.ctime_ns = info.st_ctime_ns


@lru_cache(maxsize=8)
def _index_for(dest: Path) -> _CompletionIndex:
    return _CompletionIndex()


def append_completion(
    record: SessionRecord, state_dir: Path | None, *, retry: bool
) -> None:
    dest = usage_root(state_dir) / "completions.jsonl"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with divisions.file_lock(dest):
        if retry and _has_dispatch_completion(dest, record.run_id):
            return
        with dest.open("a", encoding="utf-8") as fh:
            _ = fh.write(json.dumps(record.to_dict(include_turns=False)) + "\n")
    runs.log_event(
        "token-usage",
        completion_kind=record.completed_kind,
        run=record.run_id,
        unit=record.unit_id,
        division=record.division,
        repo=record.repo,
        host=record.host,
        model=record.model,
        turns=record.turn_count,
        total_input=record.cumulative.total_input,
        cache_read=record.cumulative.cache_read,
        cache_hit_rate=round(record.cumulative.cache_hit_rate, 4),
    )


def _has_dispatch_completion(dest: Path, dispatch_id: str) -> bool:
    index = _index_for(dest)
    try:
        index.refresh(dest)
    except FileNotFoundError:
        return False
    return dispatch_id in index.dispatches
