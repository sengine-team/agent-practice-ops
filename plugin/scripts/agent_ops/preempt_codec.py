"""Data types and JSON decoding for priority preemption records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class PreemptedRun:
    """One run paused or drained by a preemption."""

    run_id: str
    action: str


@dataclass(frozen=True)
class PreemptedDispatch:
    """One active local dispatch signalled to checkpoint and pause."""

    dispatch_id: str
    division: str
    repo: str
    agent: str
    pane: str


@dataclass(frozen=True)
class PreemptionRecord:
    """One active preemption holding lower-priority divisions, runs, and dispatches."""

    id: str
    below: str
    cutoff_rank: int
    reason: str
    created_at: float
    trigger_id: str = ""
    dispatch_id: str = ""
    divisions: tuple[str, ...] = ()
    runs: tuple[PreemptedRun, ...] = ()
    dispatches: tuple[PreemptedDispatch, ...] = ()


def as_map(raw: object) -> Mapping[str, object] | None:
    """Narrow ``raw`` to a string-keyed mapping, or None."""
    if not isinstance(raw, dict):
        return None
    items = cast("dict[object, object]", raw)
    return (
        cast("dict[str, object]", items)
        if all(isinstance(k, str) for k in items)
        else None
    )


def _text(row: Mapping[str, object], key: str) -> str:
    val = row.get(key)
    return val if isinstance(val, str) else ""


def _num(row: Mapping[str, object], key: str) -> float:
    val = row.get(key)
    return (
        float(val)
        if isinstance(val, int | float) and not isinstance(val, bool)
        else 0.0
    )


def _decode_runs(raw: object) -> tuple[PreemptedRun, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        PreemptedRun(rid, act)
        for item in cast("list[object]", raw)
        if (m := as_map(item)) is not None
        and (rid := _text(m, "run_id"))
        and (act := _text(m, "action")) in ("draining", "paused")
    )


def _decode_dispatches(raw: object) -> tuple[PreemptedDispatch, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        PreemptedDispatch(
            did,
            _text(m, "division"),
            _text(m, "repo"),
            _text(m, "agent"),
            _text(m, "pane"),
        )
        for item in cast("list[object]", raw)
        if (m := as_map(item)) is not None and (did := _text(m, "dispatch_id"))
    )


def decode_record(row: Mapping[str, object]) -> PreemptionRecord | None:
    """Decode one JSON object into a ``PreemptionRecord``, or None if invalid."""
    pid, below = _text(row, "id"), _text(row, "below")
    if not pid or not below:
        return None
    raw_divs = row.get("divisions")
    divs = (
        tuple(d for d in cast("list[object]", raw_divs) if isinstance(d, str) and d)
        if isinstance(raw_divs, list)
        else ()
    )
    return PreemptionRecord(
        id=pid,
        below=below,
        cutoff_rank=round(_num(row, "cutoff_rank")),
        reason=_text(row, "reason"),
        created_at=_num(row, "created_at"),
        trigger_id=_text(row, "trigger_id"),
        dispatch_id=_text(row, "dispatch_id"),
        divisions=divs,
        runs=_decode_runs(row.get("runs")),
        dispatches=_decode_dispatches(row.get("dispatches")),
    )
