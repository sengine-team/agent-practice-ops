"""Shadow-only attribution ledger and per-acceptance report for routing baselines.

Reads in-memory evidence only. It starts no worker, calls no model and writes
nothing outside the ledger object it is given.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

Kind = Literal["cost", "acceptance", "abandonment", "defect"]
Status = Literal["accepted", "duplicate", "conflict"]
Measure = Literal["known", "unknown", "undefined"]


@dataclass(frozen=True, kw_only=True)
class Evidence:
    """One receipt. Costs without a feature stay in the unlinked pool."""

    kind: Kind
    feature_id: str | None
    model: str | None = None
    tokens: int | None = None
    role: str = "build"


@dataclass(frozen=True, kw_only=True)
class Receipt:
    status: Status
    event_id: str


@dataclass(kw_only=True)
class Ledger:
    events: dict[str, tuple[str, Evidence]] = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)
    suspended: set[str] = field(default_factory=set)

    def record(self, assignment_id: str, event_id: str, evidence: Evidence) -> Receipt:
        """Accept identical repeats once; flag conflicts and suspend the task."""
        prior = self.events.get(event_id)
        if prior is None:
            self.events[event_id] = (assignment_id, evidence)
            return Receipt(status="accepted", event_id=event_id)
        if prior == (assignment_id, evidence):
            return Receipt(status="duplicate", event_id=event_id)
        self.conflicts.append(event_id)
        self.suspended.add(assignment_id)
        self.suspended.add(prior[0])
        return Receipt(status="conflict", event_id=event_id)


@dataclass(frozen=True, kw_only=True)
class Ratio:
    measure: Measure
    total: int | None
    partial: int
    acceptances: int

    def value(self) -> Fraction | None:
        if self.measure != "known" or self.total is None:
            return None
        return Fraction(self.total, self.acceptances)

    def partial_value(self) -> Fraction | None:
        if self.measure != "unknown" or not self.acceptances:
            return None
        return Fraction(self.partial, self.acceptances)


@dataclass(frozen=True, kw_only=True)
class Report:
    acceptances: int
    abandoned: int
    defects: int
    tokens: Ratio
    usd_trillionths: Ratio
    unlinked_tokens: int
    unlinked_unknown: int
    conflicts: tuple[str, ...]

    def promotable(self) -> bool:
        return (
            not self.conflicts
            and self.tokens.measure == "known"
            and self.usd_trillionths.measure == "known"
        )


def _ratio(values: Iterable[int | None], acceptances: int) -> Ratio:
    items = list(values)
    partial = sum(v for v in items if v is not None)
    if not acceptances:
        return Ratio(measure="undefined", total=None, partial=partial, acceptances=0)
    if any(v is None for v in items):
        return Ratio(
            measure="unknown", total=None, partial=partial, acceptances=acceptances
        )
    return Ratio(
        measure="known", total=partial, partial=partial, acceptances=acceptances
    )


def report(ledger: Ledger, rates: Mapping[str, int]) -> Report:
    """Charge every linked cost to the arm, including failed and abandoned work.

    `rates` maps model to USD micros per million tokens, so tokens times rate is
    USD trillionths with no rounding. A missing rate or counter is unknown.
    """
    accepted: set[str] = set()
    abandoned: set[str] = set()
    defects = 0
    tokens: list[int | None] = []
    usd: list[int | None] = []
    unlinked = unlinked_unknown = 0
    for _, evidence in ledger.events.values():
        match evidence.kind:
            case "acceptance" if evidence.feature_id:
                accepted.add(evidence.feature_id)
            case "abandonment" if evidence.feature_id:
                abandoned.add(evidence.feature_id)
            case "defect":
                defects += 1
            case "cost" if evidence.feature_id is None:
                if evidence.tokens is None:
                    unlinked_unknown += 1
                else:
                    unlinked += evidence.tokens
            case "cost":
                rate = rates.get(evidence.model or "")
                tokens.append(evidence.tokens)
                usd.append(
                    None
                    if evidence.tokens is None or rate is None
                    else evidence.tokens * rate
                )
            case _:
                pass
    count = len(accepted - abandoned)
    return Report(
        acceptances=count,
        abandoned=len(abandoned),
        defects=defects,
        tokens=_ratio(tokens, count),
        usd_trillionths=_ratio(usd, count),
        unlinked_tokens=unlinked,
        unlinked_unknown=unlinked_unknown,
        conflicts=tuple(ledger.conflicts),
    )
