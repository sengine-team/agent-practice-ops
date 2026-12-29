from __future__ import annotations

import json
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree, runs
from agent_ops.brief_records import brief_from_json
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import BinaryIO


@dataclass(frozen=True)
class StateCleanup:
    removed: int = 0


def _event_ts(line: str) -> float | None:
    raw = loads_object(line)
    stamp = None if raw is None else raw.get("ts")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    return float(stamp)


def _scan(
    source: BinaryIO, cutoff: float, output: Callable[[bytes], int] | None = None
) -> int:
    removed = 0
    for line in source:
        stamp = _event_ts(line.decode("utf-8"))
        if stamp is not None and stamp < cutoff:
            removed += 1
        elif output is not None:
            _ = output(line)
    return removed


def prune_events(path: Path, cutoff: float, *, apply: bool) -> StateCleanup:
    """Stream the ledger. Only stage a replacement when records have expired."""
    with runs.file_lock(path) if apply else nullcontext():
        if not path.is_file():
            return StateCleanup()
        try:
            source = path.open("rb")
        except OSError:
            return StateCleanup()
        with source:
            try:
                from agent_ops.native_reports import event_count

                removed = event_count(source, cutoff)
                if removed is None:
                    removed = _scan(source, cutoff)
            except (OSError, UnicodeError):
                return StateCleanup()
            if not apply or not removed:
                return StateCleanup(removed)
            _ = source.seek(0)
            staging_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=path.parent, prefix=f".{path.name}.", delete=False
                ) as staged:
                    staging_path = Path(staged.name)
                    if _scan(source, cutoff, staged.write) != removed:
                        return StateCleanup()
                staging_path.chmod(runs.FILE_MODE)
                _ = staging_path.replace(path)
            finally:
                if staging_path is not None:
                    staging_path.unlink(missing_ok=True)
            return StateCleanup(removed)


def _decodes(row: object) -> bool:
    return isinstance(row, JsonObject) and brief_from_json(row) is not None


def _damaged(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
        rows: object = json.loads(text, object_pairs_hook=JsonObject)
    except (OSError, ValueError):
        return True
    return not (is_list(rows) and all(map(_decodes, rows)))


def damaged_briefs(state: Path) -> tuple[Path, ...]:
    """Brief files with a part that does not decode, so open briefs are unknown."""
    return tuple(filter(_damaged, sorted((state / "briefs").glob("*.json"))))


def briefs_readable(state: Path) -> bool:
    return not damaged_briefs(state)


def waiting_dispatch_ids(state: Path) -> frozenset[str]:
    """Return dispatch IDs with an open ``blocker`` or ``decision`` brief."""
    return frozenset(
        b.run_id
        for b in dispatch_worktree.worker_reports(state)
        if b.severity in ("blocker", "decision") and b.resolved is None
    )
