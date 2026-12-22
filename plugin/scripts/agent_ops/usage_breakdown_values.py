"""Normalize and combine the token buckets used by usage reports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.usage_breakdowns import ContextObservation, UsageTotals
from agent_ops.usage_event_fields import (
    int_value,
    nonneg_int,
    opt_nonneg_int,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


@dataclass(frozen=True)
class TokenBuckets:
    """Normalized input/cache/output/reasoning token counts for a turn or aggregate."""

    uncached_input: int = 0
    cache_read: int = 0
    cache_write: int | None = None
    output: int = 0
    reasoning: int | None = None

    @property
    def total_input(self) -> int:
        return self.uncached_input + self.cache_read + (self.cache_write or 0)

    @property
    def cache_hit_rate(self) -> float:
        total = self.total_input
        return (self.cache_read / total) if total > 0 else 0.0

    def usage_totals(self, model_calls: int) -> UsageTotals:
        return UsageTotals(self.total_input, self.output, model_calls)

    def to_dict(self) -> dict[str, object]:
        return {
            "uncached_input": self.uncached_input,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
            "output": self.output,
            "reasoning": self.reasoning,
            "total_input": self.total_input,
            "cache_hit_rate": round(self.cache_hit_rate, 6),
        }


def combine_buckets(items: Iterable[TokenBuckets]) -> TokenBuckets:
    """Sum token buckets while preserving ``None`` for unreported optional buckets."""
    uncached = cache_read = output = 0
    cache_write: int | None = None
    reasoning: int | None = None
    for item in items:
        uncached += item.uncached_input
        cache_read += item.cache_read
        output += item.output
        if item.cache_write is not None:
            cache_write = (cache_write or 0) + item.cache_write
        if item.reasoning is not None:
            reasoning = (reasoning or 0) + item.reasoning
    return TokenBuckets(uncached, cache_read, cache_write, output, reasoning)


def usage_buckets(
    usage: Mapping[str, object], keys: tuple[str, str, str, str, str]
) -> TokenBuckets:
    total_in = nonneg_int(usage, keys[0])
    cache_read = nonneg_int(usage, keys[1])
    cache_write = opt_nonneg_int(usage, keys[2])
    return TokenBuckets(
        uncached_input=max(0, total_in - cache_read - (cache_write or 0)),
        cache_read=cache_read,
        cache_write=cache_write,
        output=nonneg_int(usage, keys[3]),
        reasoning=opt_nonneg_int(usage, keys[4]),
    )


def turn_evidence(
    turn_id: str,
    usage: Mapping[str, object],
    input_key: str,
    buckets: TokenBuckets,
    *,
    calls: int = 1,
) -> ContextObservation:
    raw_input = int_value(usage.get(input_key))
    overhead_key = (
        "promptOverheadTokens"
        if input_key == "inputTokens"
        else "prompt_overhead_tokens"
    )
    return ContextObservation(
        turn_id=turn_id,
        input_tokens=buckets.total_input
        if raw_input is not None and raw_input >= 0
        else None,
        model_calls=calls,
        prompt_overhead_tokens=int_value(usage.get(overhead_key)),
    )
