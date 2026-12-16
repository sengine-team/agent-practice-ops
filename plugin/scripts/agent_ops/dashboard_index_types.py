"""Normalized inputs, checkpoints, rates, and usage projections."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

type UsageGroup = Literal[
    "role", "model", "role_model", "plugin", "skill", "tool", "context"
]
type UsageWindow = Literal["6h", "24h", "7d"]
type LineDecoder = Callable[[str, str, int, str], DecodedLine]


class DashboardIndexError(RuntimeError):
    """A source, fact, or bounded query failed its deterministic contract."""


@dataclass(frozen=True, kw_only=True)
class UsageFact:
    """One global stable-ID fact; ``context_tokens`` is a Phase 1 logical-turn peak."""

    event_id: str
    occurred_at: float
    host: str = "unknown"
    division: str = ""
    repo: str = ""
    role: str = "unknown"
    model: str = "unknown"
    session_id: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    calls: int | None = None
    turns: int | None = None
    plugin: str | None = None
    skill: str | None = None
    tool: str | None = None
    context_tokens: int | None = None


@dataclass(frozen=True, kw_only=True)
class DecodedLine:
    """Facts and the persistable decoder state after one complete source line."""

    facts: tuple[UsageFact, ...]
    state: str


@dataclass(frozen=True, kw_only=True)
class SourceSpec:
    """A primary, rotated, or sidecar stream.  Each uses an independent source ID."""

    source_id: str
    path: Path
    decoder: LineDecoder
    initial_state: str = ""


@dataclass(frozen=True, kw_only=True)
class SourceCheckpoint:
    """State committed with all facts from the source's complete lines."""

    source_id: str
    path: str
    device: int
    inode: int
    offset: int
    line_number: int
    head_digest: str
    decoder_state: str
    observed_at: float


@dataclass(frozen=True, kw_only=True)
class IngestResult:
    """The bounded ingestion result; callers may resume until ``complete`` is true."""

    source_id: str
    offset: int
    line_number: int
    inserted: int
    duplicate: int
    replaced: bool
    complete: bool
    observed_at: float


@dataclass(frozen=True, kw_only=True)
class ModelRate:
    """Local USD-micros-per-million-token prices for one exact model."""

    input_usd_micros_per_million: int
    output_usd_micros_per_million: int
    cached_input_usd_micros_per_million: int = 0


@dataclass(frozen=True, kw_only=True)
class RateBook:
    """Versioned local cost data; models absent from ``rates`` remain unpriced."""

    version: str = "unpriced"
    rates: Mapping[str, ModelRate] = field(default_factory=dict[str, ModelRate])

    def estimate(
        self, model: str, input_tokens: int, output_tokens: int, cached_tokens: int
    ) -> int | None:
        """Calculate a deterministic integer estimate without floating point money."""
        rate = self.rates.get(model)
        if rate is None:
            return None
        uncached_tokens = max(0, input_tokens - cached_tokens)
        return (
            uncached_tokens * rate.input_usd_micros_per_million
            + output_tokens * rate.output_usd_micros_per_million
            + cached_tokens * rate.cached_input_usd_micros_per_million
        ) // 1_000_000


@dataclass(frozen=True, kw_only=True)
class UsageQuery:
    """A bounded usage aggregation with optional exact Phase 1 dimensions."""

    group: UsageGroup
    window: UsageWindow = "24h"
    division: str | None = None
    repo: str | None = None
    role: str | None = None
    model: str | None = None
    limit: int = 50


@dataclass(frozen=True, kw_only=True)
class UsageMetrics:
    """Missing measurements use None, including groups with no priced usage."""

    calls: int | None = None
    turns: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    invocations: int = 0
    peak_input_tokens: int | None = None
    p50_input_tokens: int | None = None
    p90_input_tokens: int | None = None
    estimated_usd_micros: int | None = None
    unpriced_calls: int = 0


@dataclass(frozen=True, kw_only=True)
class UsageRow:
    """A structured group key and its measured values."""

    key: tuple[str | None, ...]
    metrics: UsageMetrics


@dataclass(frozen=True, kw_only=True)
class MetricCoverage:
    """Observed and eligible event counts for one host/metric pair."""

    observed: int
    eligible: int


@dataclass(frozen=True, kw_only=True)
class ContextSession:
    """A large observed session, deliberately omitting transcript contents."""

    session_id: str
    host: str
    model: str
    peak_input_tokens: int


@dataclass(frozen=True, kw_only=True)
class UsageResult:
    """Read-only index projection shared by dashboard transports."""

    window_start: float
    as_of: float
    rows: tuple[UsageRow, ...]
    total: int
    totals: UsageMetrics
    coverage: Mapping[str, Mapping[str, MetricCoverage]]
    rate_version: str
    top_sessions: tuple[ContextSession, ...] = ()
