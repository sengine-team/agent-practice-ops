"""Rank and price aggregated dashboard usage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.dashboard_index_types import UsageMetrics

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from agent_ops.dashboard_index_types import RateBook, UsageGroup


@dataclass(frozen=True)
class Aggregate:
    key: tuple[str | None, ...]
    model: str
    calls: int | None
    turns: int | None
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    invocations: int
    peak: int | None = None
    p50: int | None = None
    p90: int | None = None
    components: tuple[Aggregate, ...] = ()


def metrics(rates: RateBook, aggregates: Sequence[Aggregate]) -> UsageMetrics:
    estimated, unpriced = _cost(rates, aggregates)
    only = aggregates[0] if len(aggregates) == 1 else None
    return UsageMetrics(
        calls=_measured_total(item.calls for item in aggregates),
        turns=_measured_total(item.turns for item in aggregates),
        input_tokens=_measured_total(item.input_tokens for item in aggregates),
        output_tokens=_measured_total(item.output_tokens for item in aggregates),
        cached_input_tokens=_measured_total(
            item.cached_input_tokens for item in aggregates
        ),
        invocations=sum(item.invocations for item in aggregates),
        peak_input_tokens=only.peak if only is not None else None,
        p50_input_tokens=only.p50 if only is not None else None,
        p90_input_tokens=only.p90 if only is not None else None,
        estimated_usd_micros=estimated,
        unpriced_calls=unpriced,
    )


def combine(key: tuple[str | None, ...], items: Sequence[Aggregate]) -> Aggregate:
    return Aggregate(
        key=key,
        model="",
        calls=_measured_total(item.calls for item in items),
        turns=_measured_total(item.turns for item in items),
        input_tokens=_measured_total(item.input_tokens for item in items),
        output_tokens=_measured_total(item.output_tokens for item in items),
        cached_input_tokens=_measured_total(item.cached_input_tokens for item in items),
        invocations=sum(item.invocations for item in items),
        components=tuple(items),
    )


def sort_key(group: UsageGroup, item: Aggregate) -> tuple[int, tuple[str, ...]]:
    if group == "context":
        measure = item.peak or 0
    elif group in {"plugin", "skill", "tool"}:
        measure = item.invocations
    else:
        measure = item.input_tokens or 0
    return -measure, tuple(value or "" for value in item.key)


def _measured_total(values: Iterable[int | None]) -> int | None:
    measured = [value for value in values if value is not None]
    return sum(measured) if measured else None


def _price(rates: RateBook, item: Aggregate) -> int | None:
    tokens = (item.input_tokens, item.output_tokens, item.cached_input_tokens)
    if tokens == (None, None, None):
        return None
    return rates.estimate(item.model, *(value or 0 for value in tokens))


def _cost(rates: RateBook, aggregates: Sequence[Aggregate]) -> tuple[int | None, int]:
    estimated: int | None = None
    unpriced = 0
    for item in aggregates:
        for component in item.components or (item,):
            price = _price(rates, component)
            if price is None:
                unpriced += component.calls or 0
            else:
                estimated = (estimated or 0) + price
    return estimated, unpriced
