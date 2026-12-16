"""Core value types and bucket aggregation for token telemetry."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING

from agent_ops import paths, usage_breakdown_values, usage_breakdowns

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.usage_breakdowns import ContextObservation, ModelUsage

TokenBuckets = usage_breakdown_values.TokenBuckets
combine_buckets = usage_breakdown_values.combine_buckets

HOSTS: tuple[str, ...] = ("claude", "codex", "grok", "agy")
DEFAULT_CACHE_HIT_THRESHOLD = 0.60
DEFAULT_MIN_TURNS = 2


@dataclass(frozen=True)
class TurnUsage:
    """One deduplicated model turn or call extracted from a host transcript."""

    index: int
    buckets: TokenBuckets
    model: str = ""
    timestamp: float | None = None
    model_calls: int = 1
    context: ContextObservation | None = field(default=None, compare=False)
    allocations: tuple[ModelUsage, ...] = field(default=(), compare=False)

    def model_usage(self, host: str) -> tuple[usage_breakdowns.ModelUsage, ...]:
        total = self.buckets.usage_totals(self.model_calls)
        if self.allocations:
            assigned = sum(
                (row.totals for row in self.allocations), usage_breakdowns.UsageTotals()
            )
            return self.allocations if total.remainder(assigned) is not None else ()
        if host != "grok" or (
            self.context is not None and self.context.model_calls == 1
        ):
            return (usage_breakdowns.ModelUsage(self.model, total),)
        return ()

    def context_observation(self) -> usage_breakdowns.ContextObservation:
        return self.context or usage_breakdowns.ContextObservation(
            turn_id="", input_tokens=None
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "model": self.model,
            "timestamp": self.timestamp,
            "model_calls": self.model_calls,
            **self.buckets.to_dict(),
        }


@dataclass(frozen=True)
class ParsedTranscript:
    """Per-turn and cumulative token usage parsed from one session transcript."""

    host: str
    transcript_path: str
    model: str
    turns: tuple[TurnUsage, ...]
    cumulative: TokenBuckets
    started_at: float | None = None
    ended_at: float | None = None

    @property
    def turn_count(self) -> int:
        return len(self.turns)

    @property
    def model_calls(self) -> int:
        return sum(turn.model_calls for turn in self.turns)


@dataclass(frozen=True)
class UsagePolicy:
    """Thresholds controlling low-cache-hit outlier detection."""

    cache_hit_threshold: float = DEFAULT_CACHE_HIT_THRESHOLD
    min_turns: int = DEFAULT_MIN_TURNS

    def with_overrides(
        self, threshold: float | None, min_turns: int | None
    ) -> UsagePolicy:
        effective_threshold = (
            self.cache_hit_threshold if threshold is None else threshold
        )
        effective_min = self.min_turns if min_turns is None else min_turns
        if not 0.0 <= effective_threshold <= 1.0:
            raise ValueError(
                f"cache hit threshold must be between 0.0 and 1.0, got {effective_threshold!r}"
            )
        if effective_min < 1:
            raise ValueError(f"min turns must be >= 1, got {effective_min!r}")
        return UsagePolicy(
            cache_hit_threshold=effective_threshold, min_turns=effective_min
        )


@dataclass(frozen=True)
class TranscriptBinding:
    """Metadata linking a host transcript path to a division, repo, run, or unit."""

    host: str
    transcript_path: str
    division: str = ""
    repo: str = ""
    run_id: str = ""
    unit_id: str = ""
    mode: str = ""
    session_id: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def with_scope(
        self, division: str, repo: str, run_id: str, unit_id: str
    ) -> TranscriptBinding:
        return replace(
            self,
            division=division or self.division,
            repo=repo or self.repo,
            run_id=run_id or self.run_id,
            unit_id=unit_id or self.unit_id,
        )


@dataclass(frozen=True)
class SessionRecord:
    """Persisted cumulative and per-turn token usage for one agent session."""

    session_key: str
    host: str
    model: str
    transcript_path: str
    division: str
    repo: str
    run_id: str
    unit_id: str
    mode: str
    session_id: str
    updated_at: float
    turn_count: int
    model_calls: int
    cumulative: TokenBuckets
    turns: tuple[TurnUsage, ...] = ()
    completed: bool = False
    completed_kind: str = ""

    @property
    def effective_turns(self) -> int:
        return max(self.turn_count, self.model_calls)

    def with_scope(
        self, division: str, repo: str, run_id: str, unit_id: str
    ) -> SessionRecord:
        return replace(
            self,
            division=division or self.division,
            repo=repo or self.repo,
            run_id=run_id or self.run_id,
            unit_id=unit_id or self.unit_id,
        )

    def to_dict(self, *, include_turns: bool = True) -> dict[str, object]:
        data: dict[str, object] = {
            "session_key": self.session_key,
            "host": self.host,
            "model": self.model,
            "transcript_path": self.transcript_path,
            "division": self.division,
            "repo": self.repo,
            "run_id": self.run_id,
            "unit_id": self.unit_id,
            "mode": self.mode,
            "session_id": self.session_id,
            "updated_at": self.updated_at,
            "turn_count": self.turn_count,
            "model_calls": self.model_calls,
            "completed": self.completed,
            "completed_kind": self.completed_kind,
            "cumulative": self.cumulative.to_dict(),
        }
        if include_turns:
            data["turns"] = [turn.to_dict() for turn in self.turns]
        return data


class TurnCollector:
    """Order-preserving deduplicator for host turns keyed by message/response/step ID."""

    def __init__(self) -> None:
        self._by_key: dict[str, TurnUsage] = {}
        self._anon: list[TurnUsage] = []

    def add(self, key: str, turn: TurnUsage) -> None:
        if not key:
            self._anon.append(turn)
            return
        self._by_key[key] = turn

    def items(self) -> list[TurnUsage]:
        return [*self._by_key.values(), *self._anon]


def session_key_for(host: str, transcript_path: str) -> str:
    """Stable short identifier for a ``(host, transcript_path)`` pair."""
    return hashlib.sha256(f"{host}:{transcript_path}".encode()).hexdigest()[:16]


def usage_root(state_dir: Path | None = None) -> Path:
    """Base state directory for persisted token usage telemetry."""
    return (paths.state_dir() if state_dir is None else state_dir) / "usage"


def safe_name(raw: str) -> str:
    """Filesystem-safe slug for binding and session identifiers."""
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in raw.strip())
    return cleaned[:96] or "unknown"
