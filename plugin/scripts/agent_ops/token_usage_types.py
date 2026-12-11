"""Core value types and bucket aggregation for token telemetry."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from agent_ops import paths

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

HOSTS: tuple[str, ...] = ("claude", "codex", "grok", "agy")
DEFAULT_CACHE_HIT_THRESHOLD = 0.60
DEFAULT_MIN_TURNS = 2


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


@dataclass(frozen=True)
class TurnUsage:
    """One deduplicated model turn or call extracted from a host transcript."""

    index: int
    buckets: TokenBuckets
    model: str = ""
    timestamp: float | None = None
    model_calls: int = 1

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
        return TranscriptBinding(
            self.host,
            self.transcript_path,
            division or self.division,
            repo or self.repo,
            run_id or self.run_id,
            unit_id or self.unit_id,
            self.mode,
            self.session_id,
            self.updated_at,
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
        return SessionRecord(
            self.session_key,
            self.host,
            self.model,
            self.transcript_path,
            division or self.division,
            repo or self.repo,
            run_id or self.run_id,
            unit_id or self.unit_id,
            self.mode,
            self.session_id,
            self.updated_at,
            self.turn_count,
            self.model_calls,
            self.cumulative,
            self.turns,
            self.completed,
            self.completed_kind,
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
        self._order: list[str] = []
        self._anon: list[TurnUsage] = []

    def add(self, key: str, turn: TurnUsage) -> None:
        if not key:
            self._anon.append(turn)
            return
        if key not in self._by_key:
            self._order.append(key)
        self._by_key[key] = turn

    def items(self) -> list[TurnUsage]:
        return [*(self._by_key[k] for k in self._order), *self._anon]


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
