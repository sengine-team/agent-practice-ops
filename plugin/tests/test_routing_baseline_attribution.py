"""Handoff 2 of the routing plan: attribution and per-acceptance reports."""

from __future__ import annotations

from fractions import Fraction

from agent_ops.routing_baseline_attribution import Evidence, Ledger, report

ONE_USD_PER_MILLION = 1_000_000


def fixture(*, abandoned_tokens: int | None = 20) -> Ledger:
    ledger = Ledger()
    costs = {
        "build": ("model-a", 50, "build"),
        "retry": ("model-a", 10, "build"),
        "review": ("model-a", 10, "review"),
        "repair": ("model-a", 10, "repair"),
    }
    for event, (model, tokens, role) in costs.items():
        receipt = ledger.record(
            "assign-1",
            event,
            Evidence(
                kind="cost", feature_id="f1", model=model, tokens=tokens, role=role
            ),
        )
        assert receipt.status == "accepted"
    review = Evidence(
        kind="cost", feature_id="f1", model="model-a", tokens=10, role="review"
    )
    assert ledger.record("assign-1", "review", review).status == "duplicate"
    _ = ledger.record(
        "assign-1", "accept", Evidence(kind="acceptance", feature_id="f1")
    )
    _ = ledger.record(
        "assign-2",
        "abandoned-build",
        Evidence(
            kind="cost", feature_id="f2", model="model-b", tokens=abandoned_tokens
        ),
    )
    _ = ledger.record(
        "assign-2", "abandon", Evidence(kind="abandonment", feature_id="f2")
    )
    return ledger


def test_full_fixture_counts_each_receipt_once() -> None:
    rates = {"model-a": ONE_USD_PER_MILLION, "model-b": ONE_USD_PER_MILLION}
    result = report(fixture(), rates)
    assert result.acceptances == 1
    assert result.abandoned == 1
    assert result.tokens.value() == 100
    usd = result.usd_trillionths.value()
    assert usd is not None
    assert usd / 10**12 == Fraction(100, 10**6)
    assert result.promotable()


def test_missing_rate_leaves_usd_unknown_with_partial() -> None:
    result = report(fixture(), {"model-a": ONE_USD_PER_MILLION})
    assert result.tokens.value() == 100
    assert result.usd_trillionths.measure == "unknown"
    assert result.usd_trillionths.value() is None
    partial = result.usd_trillionths.partial_value()
    assert partial is not None
    assert partial / 10**12 == Fraction(80, 10**6)
    assert not result.promotable()


def test_missing_counters_leave_both_unknown() -> None:
    result = report(fixture(abandoned_tokens=None), {"model-a": ONE_USD_PER_MILLION})
    assert result.tokens.measure == "unknown"
    assert result.tokens.partial_value() == 80
    assert result.usd_trillionths.measure == "unknown"
    assert not result.promotable()


def test_zero_acceptances_are_undefined() -> None:
    ledger = Ledger()
    _ = ledger.record(
        "a", "e", Evidence(kind="cost", feature_id="f", model="m", tokens=5)
    )
    result = report(ledger, {"m": ONE_USD_PER_MILLION})
    assert result.tokens.measure == "undefined"
    assert result.usd_trillionths.measure == "undefined"
    assert result.tokens.partial_value() is None
    assert not result.promotable()


def test_conflicting_repeat_is_flagged_and_suspends() -> None:
    ledger = fixture()
    changed = Evidence(
        kind="cost", feature_id="f1", model="model-a", tokens=11, role="review"
    )
    assert ledger.record("assign-1", "review", changed).status == "conflict"
    assert ledger.suspended == {"assign-1"}
    result = report(
        ledger, {"model-a": ONE_USD_PER_MILLION, "model-b": ONE_USD_PER_MILLION}
    )
    assert result.conflicts == ("review",)
    assert result.tokens.value() == 100
    assert not result.promotable()


def test_unlinked_cost_stays_out_of_features() -> None:
    ledger = fixture()
    _ = ledger.record(
        "pool",
        "oversee",
        Evidence(kind="cost", feature_id=None, model="model-a", tokens=30),
    )
    result = report(
        ledger, {"model-a": ONE_USD_PER_MILLION, "model-b": ONE_USD_PER_MILLION}
    )
    assert result.tokens.value() == 100
    assert result.unlinked_tokens == 30
