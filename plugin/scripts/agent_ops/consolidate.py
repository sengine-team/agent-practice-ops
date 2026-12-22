"""Plan deterministic duplicate groups without changing the source records."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import consolidate_holds, consolidate_records
from agent_ops.consolidate_refile import refile_handoff as refile_handoff
from agent_ops.consolidate_refile import refiled_summary as refiled_summary

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from agent_ops.consolidate_keys import CauseKey
    from agent_ops.consolidate_records import BriefRecord, Candidate
    from agent_ops.jsontypes import JsonObject

    BriefDecoder = Callable[[JsonObject], BriefRecord | None]

FRESH_SECONDS = 3600
StateError = consolidate_holds.StateError


@dataclass(frozen=True)
class Group:
    """A proposed survivor and the other eligible records in the group."""

    key: CauseKey
    survivor: str
    copies: tuple[str, ...]
    before: int

    def line(self) -> str:
        return (
            f"{self.key.division} {self.key.rule} {self.key.digest}: "
            f"{self.before} → {self.before - len(self.copies)} projected "
            f"(survivor {self.survivor}, copies {', '.join(self.copies)})"
        )


@dataclass(frozen=True)
class _Guard:
    protected: set[str]
    paused: set[str]
    now: float

    def skips(self, item: Candidate, division: str) -> bool:
        return (
            item.held
            or division in self.paused
            or item.id in self.protected
            or self.now - item.created < FRESH_SECONDS
        )


def _candidates(
    state: Path, decode: BriefDecoder, now: float
) -> tuple[Iterable[Candidate], _Guard]:
    handoffs = consolidate_records.read_handoffs(state)
    guard = _Guard(
        consolidate_records.protected_ids(state, handoffs),
        consolidate_records.paused_divisions(state),
        now,
    )
    items = (
        *consolidate_records.brief_candidates(state, decode),
        *consolidate_records.handoff_candidates(handoffs),
    )
    return items, guard


def plan(
    state: Path,
    decode: BriefDecoder,
    *,
    now: float,
    allowed: frozenset[str] | None = None,
) -> tuple[Group, ...]:
    """Use the oldest eligible record, with ID as the deterministic tie break."""
    items, guard = _candidates(state, decode, now)
    totals: Counter[CauseKey] = Counter()
    rows: dict[CauseKey, list[tuple[float, str]]] = defaultdict(list)
    for item in items:
        key = item.key
        if key is None or (allowed is not None and key.division not in allowed):
            continue
        totals[key] += 1
        if not guard.skips(item, key.division):
            rows[key].append((item.created, item.id))
    return tuple(
        Group(key, ordered[0], tuple(ordered[1:]), totals[key])
        for key, found in sorted(rows.items())
        if len(found) > 1
        for ordered in ([ident for _, ident in sorted(found)],)
    )


def report_lines(groups: tuple[Group, ...]) -> list[str]:
    """Render only groups that have at least two eligible records."""
    if not groups:
        return ["No eligible duplicate groups."]
    counts = Counter(group.key.rule for group in groups)
    return [
        *(f"{rule}: {count} group(s)" for rule, count in sorted(counts.items())),
        *(group.line() for group in groups),
    ]


def garden_report(
    state: Path, decode: BriefDecoder, *, now: float, allowed: frozenset[str] | None
) -> tuple[str, ...]:
    """Report unreadable hold state without changing existing upkeep behavior."""
    try:
        return tuple(report_lines(plan(state, decode, now=now, allowed=allowed)))
    except StateError as exc:
        return (f"Consolidation preview unavailable ({exc})",)
