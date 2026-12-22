"""Dashboard turn facts."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from threading import RLock
from typing import TYPE_CHECKING

from agent_ops import token_usage, usage_breakdowns
from agent_ops.transcript_archive import grok_activity_path, source_stamp
from agent_ops.usage_events_io import read_activity

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_ops.dashboard_index_types import UsageFact


@dataclass(frozen=True)
class _ActivityCacheEntry:
    """One compact activity projection tied to its source generation."""

    stamp: tuple[int, ...]
    projection: _ActivityProjection


@dataclass(frozen=True)
class _ActivityProjection:
    """Only the activity fields used to construct dashboard facts."""

    prompts: tuple[tuple[object, tuple[str, ...]], ...]
    tools: tuple[tuple[object, str, str], ...]


_ACTIVITY_CACHE_LIMIT = 64

_ACTIVITY_CACHE_ITEM_LIMIT = 128

_activity_cache: OrderedDict[tuple[str, Path], _ActivityCacheEntry] = OrderedDict()

_activity_cache_lock = RLock()


def transcript_activity(host: str, transcript_path: Path) -> _ActivityProjection | None:
    """Reuse a small activity projection when metadata, not transcript bytes, changed."""
    source = grok_activity_path(transcript_path) if host == "grok" else transcript_path
    stamp = source_stamp(source)
    key = host, source
    if stamp:
        with _activity_cache_lock:
            entry = _activity_cache.get(key)
            if entry is not None and entry.stamp == stamp:
                _activity_cache.move_to_end(key)
                return entry.projection
    activity = read_activity(host, transcript_path)
    if activity is None:
        return None
    projection = _ActivityProjection(
        tuple((prompt.timestamp, prompt.skills) for prompt in activity.prompts),
        tuple((tool.timestamp, tool.name, tool.skill) for tool in activity.tools),
    )
    if len(projection.prompts) + len(projection.tools) > _ACTIVITY_CACHE_ITEM_LIMIT:
        return projection
    if stamp:
        with _activity_cache_lock:
            _activity_cache[key] = _ActivityCacheEntry(stamp, projection)
            _activity_cache.move_to_end(key)
            while len(_activity_cache) > _ACTIVITY_CACHE_LIMIT:
                _ = _activity_cache.popitem(last=False)
    return projection


def turn_facts(scope: UsageFact, turn: token_usage.TurnUsage) -> Iterator[UsageFact]:
    totals = turn.buckets.usage_totals(turn.model_calls)
    models = turn.model_usage(scope.host)
    remaining = totals.remainder(
        sum((model.totals for model in models), usage_breakdowns.UsageTotals())
    )
    if remaining is not None and remaining != usage_breakdowns.UsageTotals():
        models = (*models, usage_breakdowns.ModelUsage("unknown", remaining))
    for i, model in enumerate(models):
        yield replace(
            scope,
            event_id=f"{scope.event_id}:model:{i}",
            model=model.model or "unknown",
            input_tokens=model.totals.input_tokens,
            output_tokens=model.totals.output_tokens,
            calls=model.totals.model_calls,
            turns=1 if i == 0 else None,
            cached_input_tokens=turn.buckets.cache_read if len(models) == 1 else None,
        )
