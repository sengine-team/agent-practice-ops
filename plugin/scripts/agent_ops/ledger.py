"""A parallel run's ledger: ``<git common dir>/agent-ops/<run_id>/ledger.jsonl``.

Workers, the hook and the integrator append to it; nothing rewrites it. Each
line is one JSON object with ``time``, ``kind`` and that kind's fields, such
as ``claim``, ``takeover``, ``release`` or ``need``. Every worktree of the
repo shares the one file, because it lives in the git common dir.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops.jsontypes import loads_object
from agent_ops.runs import DIR_MODE, FILE_MODE

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

LEDGER_FILE = "ledger.jsonl"

# Entry kinds that more than one module writes or reads.
MERGING = "merging"  # written before a merge; merged, blocked or interrupted resolve it
MERGED = "merged"
BLOCKED = "blocked"
MERGE_FAILED = "merge-failed"  # a merge failed and is being backed out
INTERRUPTED = "interrupted"  # an unfinished merge backed out; the unit stays done


@dataclass(frozen=True)
class Entry:
    """One ledger line."""

    time: float
    kind: str
    fields: Mapping[str, object] = field(default_factory=dict[str, object])


def ledger_path(folder: Path) -> Path:
    """The ledger in a run's units folder (``units.units_dir``)."""
    return folder / LEDGER_FILE


def append(folder: Path, kind: str, now: float, **fields: object) -> None:
    """Add one line. One ``write`` on an ``O_APPEND`` file, so concurrent
    writers never interleave inside a line."""
    if not folder.is_dir():
        folder.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        folder.chmod(DIR_MODE)
    line = json.dumps({"time": now, "kind": kind, **fields}, default=str)
    fd = os.open(ledger_path(folder), os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
    try:
        os.fchmod(fd, FILE_MODE)
        _ = os.write(fd, f"{line}\n".encode())
    finally:
        os.close(fd)


def _entry(line: str) -> Entry | None:
    raw = loads_object(line)
    if raw is None:
        return None
    time = raw.pop("time", None)
    kind = raw.pop("kind", None)
    if isinstance(time, bool) or not isinstance(time, (int, float)):
        return None
    if not isinstance(kind, str):
        return None
    return Entry(float(time), kind, dict(raw))


def read(folder: Path) -> list[Entry]:
    """Every readable line, oldest first; unreadable lines are skipped."""
    try:
        text = ledger_path(folder).read_text()
    except FileNotFoundError:
        return []
    found = (_entry(line) for line in text.splitlines() if line.strip())
    return [entry for entry in found if entry is not None]


def external_units(entries: Iterable[Entry]) -> frozenset[str]:
    """Units with a recorded external landing, including stale evidence."""
    return frozenset(
        unit
        for entry in entries
        if entry.kind == MERGED
        and "target_ref" in entry.fields
        and isinstance(unit := entry.fields.get("unit"), str)
    )


def append_durable(folder: Path, kind: str, now: float, **fields: object) -> None:
    """Sync before a dependent report is delivered. Caller serializes retries."""
    path = ledger_path(folder)
    if path.exists() and path.stat().st_size:
        with path.open("ab+") as stream:
            _ = stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                _ = stream.write(b"\n")
    append(folder, kind, now, **fields)
    with path.open("rb") as stream:
        os.fsync(stream.fileno())
    fd = os.open(folder, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
