"""Price explicitly disjoint text-token buckets with a fixed local schedule."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops.routing_baseline_capture import JsonObject, read_json

if TYPE_CHECKING:
    from pathlib import Path

Buckets = Mapping[str, int | None]
Rates = Mapping[str, int]


@dataclass(frozen=True, kw_only=True)
class Threshold:
    tokens: int
    equality: Literal["standard", "long"]
    long: Rates


@dataclass(frozen=True, kw_only=True)
class Schedule:
    standard: Rates
    threshold: Threshold | None = None


@dataclass(frozen=True, kw_only=True)
class Request:
    model: str
    rate_version: str
    prompt_tokens: int | None
    buckets: Buckets


@dataclass(frozen=True, kw_only=True)
class Charge:
    # USD trillionths = tokens times USD micros per million, with no rounding.
    components: Mapping[str, int]
    comparison_components: Mapping[str, int]
    unknown: str | None = None

    def usd_trillionths(self) -> int | None:
        return sum(self.components.values()) if self.unknown is None else None


def price(request: Request, book: RateBook) -> Charge:
    """Price one request and retain standard-context costs for comparison."""
    schedule = (
        book.schedules.get(request.model)
        if request.rate_version == book.version
        else None
    )
    if schedule is None:
        return Charge(
            components={},
            comparison_components={},
            unknown="unknown_rate_version_or_model",
        )
    return _charge(request, schedule)


def _applicable_rates(request: Request, schedule: Schedule) -> Rates | None:
    threshold = schedule.threshold
    if threshold is None:
        return schedule.standard
    prompt = request.prompt_tokens
    if prompt is None or prompt < 0:
        return None
    if prompt > threshold.tokens or (
        prompt == threshold.tokens and threshold.equality == "long"
    ):
        return threshold.long
    return schedule.standard


def _charge(request: Request, schedule: Schedule) -> Charge:
    rates = _applicable_rates(request, schedule)
    if rates is None:
        return Charge(
            components={}, comparison_components={}, unknown="unknown_context"
        )
    standard: dict[str, int] = {}
    applied: dict[str, int] = {}
    reason = None
    for bucket in sorted(schedule.standard.keys() | request.buckets.keys()):
        count = request.buckets.get(bucket)
        if count is None or count < 0:
            reason = "missing_or_invalid_bucket"
        elif (baseline := schedule.standard.get(bucket)) is not None and (
            rate := rates.get(bucket)
        ) is not None:
            standard[bucket] = count * baseline
            applied[bucket] = count * rate
        elif count:
            reason = "unknown_bucket_rate"
    if reason is None and request.prompt_tokens is not None:
        inputs = sum(
            count
            for bucket, count in request.buckets.items()
            if bucket != "output" and count is not None
        )
        if request.prompt_tokens != inputs:
            return Charge(
                components={},
                comparison_components={},
                unknown="inconsistent_prompt_split",
            )
    return Charge(components=applied, comparison_components=standard, unknown=reason)


@dataclass(frozen=True, kw_only=True)
class RateBook:
    version: str
    schedules: Mapping[str, Schedule]


def _rates(raw: object) -> dict[str, int]:
    if not isinstance(raw, JsonObject) or not raw:
        raise ValueError("Missing token rates")
    result: dict[str, int] = {}
    for name, rate in raw.items():
        if type(rate) is not int or rate < 0:
            raise ValueError("Rates must be nonnegative integer USD micros per million")
        result[name] = rate
    return result


def _schedule(raw: object) -> Schedule:
    if not isinstance(raw, JsonObject):
        raise ValueError("Invalid model schedule")
    base = _rates(raw.get("standard"))
    rule = raw.get("threshold")
    if rule is None:
        return Schedule(standard=base)
    if not isinstance(rule, JsonObject):
        raise ValueError("Invalid threshold")
    equality: Literal["long", "standard"]
    match rule.get("equality"):
        case "long":
            equality = "long"
        case "standard":
            equality = "standard"
        case _:
            raise ValueError("Threshold needs an equality rule")
    tokens = rule.get("tokens")
    if type(tokens) is not int or tokens <= 0:
        raise ValueError("Threshold needs positive tokens")
    long = _rates(rule.get("long"))
    if long.keys() != base.keys():
        raise ValueError("Threshold rates must cover the standard buckets")
    return Schedule(
        standard=base,
        threshold=Threshold(tokens=tokens, equality=equality, long=long),
    )


def load_book(path: Path) -> RateBook:
    """Load fixed USD text rates with explicit token rates and threshold rules."""
    data = read_json(path)
    if not isinstance(data, JsonObject):
        raise ValueError("Invalid rate book")
    version, models = data.get("version"), data.get("models")
    if not isinstance(version, str) or not version or data.get("currency") != "USD":
        raise ValueError("Rate book needs a version and USD currency")
    if not isinstance(models, JsonObject) or not models:
        raise ValueError("Rate book needs model schedules")
    return RateBook(
        version=version,
        schedules={model: _schedule(raw) for model, raw in models.items()},
    )
