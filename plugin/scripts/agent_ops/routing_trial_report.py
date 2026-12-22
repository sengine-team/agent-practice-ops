"""Keep all attempted work in its original arm, including failures and rescues."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from agent_ops.routing_baseline_pricing import RateBook


from agent_ops.routing_trial_totals import Totals as Totals
from agent_ops.routing_trial_totals import count as _count


def _add_followup(
    totals: Totals, row: JsonObject, completed: set[str], feature: str
) -> None:
    defects = _count(row.get("post_merge_defects"))
    if row.get("followup_complete") is True and defects is not None:
        completed.add(feature)
    totals.defects += defects or 0
    totals.interventions += _count(row.get("interventions")) or 0


def _add_outcome(
    totals: Totals, outcome: JsonObject, completed: bool, suspended: bool, attempts: int
) -> None:
    expected = _count(outcome.get("expected_attempts"))
    totals.expected += expected or 0
    accepted = outcome.get("accepted")
    totals.followups += int(accepted is True and completed)
    totals.accepted += int(accepted is True)
    if (
        suspended
        or type(accepted) is not bool
        or expected != attempts
        or (accepted and not expected)
    ):
        totals.gaps += 1
    elapsed = _count(outcome.get("elapsed_ms"))
    if elapsed is not None:
        totals.elapsed += elapsed
        totals.timed += 1


def summarize(
    events: list[tuple[JsonObject, JsonObject, bool]], book: RateBook | None
) -> JsonObject:
    groups: dict[str, dict[str, Totals]] = defaultdict(lambda: defaultdict(Totals))
    owners: dict[str, Totals] = {}
    attempts: dict[str, int] = defaultdict(int)
    outcomes: dict[str, JsonObject] = {}
    completed: set[str] = set()
    suspended: set[str] = set()
    for row, receipt, held in events:
        feature = str(row["feature"])
        if row["kind"] == "claim":
            totals = groups[str(row["group"])][str(receipt["arm"])]
            owners[feature] = totals
            totals.features += 1
            totals.held += int(held)
            if held:
                suspended.add(feature)
            continue
        totals = owners[feature]
        if row["kind"] == "attempt":
            attempts[feature] += 1
            totals.attempt(row, book)
        elif row["kind"] == "outcome":
            outcomes[feature] = row
        _add_followup(totals, row, completed, feature)
    for feature, totals in owners.items():
        outcome = outcomes.get(feature, JsonObject())
        _add_outcome(
            totals,
            outcome,
            feature in completed,
            feature in suspended,
            attempts.get(feature, 0),
        )
    return JsonObject(
        groups={
            group: {arm: stats.result() for arm, stats in arms.items()}
            for group, arms in groups.items()
        },
        mode="offline",
        rate_version=book.version if book else None,
    )
