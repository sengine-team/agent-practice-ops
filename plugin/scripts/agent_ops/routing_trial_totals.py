"""Routing trial totals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject
from agent_ops.routing_baseline_pricing import Request, price

if TYPE_CHECKING:
    from agent_ops.routing_baseline_pricing import RateBook


def count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


@dataclass
class Totals:
    features: int = 0
    accepted: int = 0
    expected: int = 0
    attempts: int = 0
    held: int = 0
    followups: int = 0
    retry_known: int = 0
    gaps: int = 0
    tokens: int = 0
    measured: int = 0
    priced: int = 0
    cost: int = 0
    retries: int = 0
    interventions: int = 0
    defects: int = 0
    elapsed: int = 0
    timed: int = 0
    models: dict[str, int] = field(default_factory=dict)

    def attempt(self, row: JsonObject, book: RateBook | None) -> None:
        self.attempts += 1
        self.retry_known += int(type(row.get("retry")) is bool)
        self.retries += int(row.get("retry") is True)
        model = str(row.get("model", "unknown"))
        self.models[model] = self.models.get(model, 0) + 1
        raw = row.get("buckets")
        if (
            not isinstance(raw, JsonObject)
            or not raw
            or row.get("complete") is not True
        ):
            return
        buckets = {key: count(value) for key, value in raw.items()}
        if None in buckets.values():
            return
        prompt = count(row.get("prompt_tokens"))
        if prompt is not None and prompt != sum(
            n for k, n in buckets.items() if k != "output" and n is not None
        ):
            return
        self.tokens += sum(n for n in buckets.values() if n is not None)
        self.measured += 1
        if book:
            charge = price(
                Request(
                    model=model,
                    rate_version=str(row.get("rate_version", "")),
                    prompt_tokens=prompt,
                    buckets=buckets,
                ),
                book,
            ).usd_trillionths()
            if charge is not None:
                self.cost += charge
                self.priced += 1

    def ratio(self, total: int | float, covered: int) -> JsonObject:
        subtotal = total / self.accepted if self.accepted and not self.gaps else None
        complete = not self.gaps and covered == self.attempts
        return JsonObject(
            known_total=total,
            covered=covered,
            per_accepted=subtotal if complete else None,
            partial_per_accepted=None if complete else subtotal,
            status="unknown"
            if self.gaps
            else "undefined"
            if not self.accepted
            else "complete"
            if complete
            else "unknown",
        )

    def result(self) -> JsonObject:
        return JsonObject(
            features=self.features,
            accepted=self.accepted,
            expected_attempts=self.expected,
            recorded_attempts=self.attempts,
            suspended=self.held,
            unreconciled=self.gaps,
            tokens=self.ratio(self.tokens, self.measured),
            usd=self.ratio(self.cost / 10**12, self.priced),
            retries=self.retries,
            retries_per_accepted=self.ratio(self.retries, self.retry_known)[
                "per_accepted"
            ],
            elapsed_ms_per_accepted=self.elapsed / self.accepted
            if self.accepted and not self.gaps and self.timed == self.features
            else None,
            defects_per_accepted=self.defects / self.accepted
            if self.accepted and not self.gaps and self.followups == self.accepted
            else None,
            completed_followups=self.followups,
            interventions=self.interventions,
            post_merge_defects=self.defects,
            elapsed_ms=self.elapsed,
            timed_features=self.timed,
            observed_models=self.models,
        )
