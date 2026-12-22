"""Shadow enrollment never launches a worker."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from agent_ops.jsontypes import JsonObject
from agent_ops.routing_baseline_pricing import RateBook, Schedule
from agent_ops.routing_trial import record
from agent_ops.routing_trial_report import summarize


def test_claim() -> None:
    row = JsonObject(
        kind="claim",
        feature="f",
        group="g",
        policy="1",
        comparison="builder",
        choices=JsonObject(control="a", reference="b", **{"grok-4.7": "grok-4.7"}),
        complexity=[1, 3],
        determinism=[4, 2],
        independent_low_risk=True,
        evidence="checks",
    )
    with closing(sqlite3.connect(":memory:")) as db:
        first = record(db, row, b"x" * 32)
        assert first["recommendation"] == "opus"
        assert first == record(db, row, None)
        row["policy"] = "2"
        assert record(db, row, None)["suspended"]
        row["policy"] = "1"
        assert record(db, row, None)["suspended"]


def test_attempts() -> None:
    events: list[tuple[JsonObject, JsonObject, bool]] = []
    for feature in ("a", "b"):
        events.extend(
            [
                (
                    JsonObject(kind="claim", feature=feature, group="g"),
                    JsonObject(arm="control"),
                    False,
                ),
                (
                    JsonObject(
                        kind="attempt",
                        feature=feature,
                        model="m",
                        rate_version="1",
                        buckets=JsonObject(output=10),
                        complete=True,
                    ),
                    JsonObject(),
                    False,
                ),
                (
                    JsonObject(
                        kind="outcome",
                        feature=feature,
                        accepted=feature == "a",
                        expected_attempts=1,
                        elapsed_ms=100,
                    ),
                    JsonObject(),
                    False,
                ),
            ]
        )
    rates = RateBook(
        version="1", schedules={"m": Schedule(standard={"output": 1000000})}
    )

    def measure(result: JsonObject, key: str) -> JsonObject:
        groups = result["groups"]
        assert isinstance(groups, dict)
        group: object = groups["g"]
        assert isinstance(group, dict)
        control: object = group["control"]
        assert isinstance(control, JsonObject)
        metric = control[key]
        assert isinstance(metric, JsonObject)
        return metric

    priced = summarize(events, rates)
    assert measure(priced, "tokens")["per_accepted"] == 20
    assert measure(priced, "usd")["per_accepted"] == 2e-05
    assert measure(summarize(events, None), "usd")["status"] == "unknown"
    assert measure(summarize(events[:-1], rates), "tokens")["status"] == "unknown"
