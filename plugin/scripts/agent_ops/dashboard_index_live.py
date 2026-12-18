"""Refresh the derived index from Agent Ops' normalized session telemetry."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict
from hashlib import sha256
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeIs, final

from agent_ops import token_usage, token_usage_loader
from agent_ops.dashboard_index_facts import facts
from agent_ops.dashboard_index_types import (
    UsageFact,
    UsageGroup,
    UsageQuery,
    UsageWindow,
)
from agent_ops.token_usage_codec import decode_binding, decode_session, read_json_obj
from agent_ops.token_usage_types import usage_root
from agent_ops.transcript_archive import grok_activity_path, source_stamp

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from agent_ops.dashboard_index import DashboardIndex


type _Signature = tuple[bytes, tuple[int, ...], tuple[int, ...]]


def _stored_records(root: Path) -> Iterable[token_usage.SessionRecord]:
    folder = usage_root(root) / "sessions"
    if folder.is_dir():
        for path in folder.glob("*.json"):
            raw = read_json_obj(path)
            if raw is not None and (record := decode_session(raw)) is not None:
                yield token_usage_loader.refresh_session(record)


def _bound_records(root: Path, now: float) -> Iterable[token_usage.SessionRecord]:
    folder = usage_root(root) / "bindings"
    bindings = (
        (
            decode_binding(raw)
            for path in folder.glob("*.json")
            if (raw := read_json_obj(path)) is not None
        )
        if folder.is_dir()
        else ()
    )
    for binding in chain(bindings, token_usage_loader.route_bindings(root)):
        if (
            binding is not None
            and (record := token_usage_loader.record_for_binding(binding, now=now))
            is not None
        ):
            yield record


def _dashboard_records(
    root: Path, cutoff: float, now: float
) -> Iterable[token_usage.SessionRecord]:
    known: set[str] = set()
    for record in chain(_stored_records(root), _bound_records(root, now)):
        if record.updated_at >= cutoff and record.session_key not in known:
            known.add(record.session_key)
            yield record


class _Digest(Protocol):
    def update(self, data: bytes, /) -> None: ...


def _digest_values(digest: _Digest, *values: object) -> None:
    encoded = repr(values).encode()
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)


def _digest_buckets(digest: _Digest, buckets: token_usage.TokenBuckets) -> None:
    _digest_values(
        digest,
        buckets.uncached_input,
        buckets.cache_read,
        buckets.cache_write,
        buckets.output,
        buckets.reasoning,
    )


def _record_digest(record: token_usage.SessionRecord) -> bytes:
    """Return a compact signature of every indexed record field and turn."""
    digest = sha256()
    _digest_values(
        digest,
        record.session_key,
        record.host,
        record.model,
        record.transcript_path,
        record.division,
        record.repo,
        record.run_id,
        record.unit_id,
        record.mode,
        record.session_id,
        record.updated_at,
        record.turn_count,
        record.model_calls,
        record.completed,
        record.completed_kind,
    )
    _digest_buckets(digest, record.cumulative)
    for turn in record.turns:
        _digest_values(
            digest,
            turn.index,
            turn.model,
            turn.timestamp,
            turn.model_calls,
        )
        _digest_buckets(digest, turn.buckets)
        context = turn.context
        _digest_values(
            digest,
            None if context is None else context.turn_id,
            None if context is None else context.input_tokens,
            None if context is None else context.model_calls,
            None if context is None else context.prompt_overhead_tokens,
        )
        for allocation in turn.allocations:
            _digest_values(
                digest,
                allocation.model,
                allocation.totals.input_tokens,
                allocation.totals.output_tokens,
                allocation.totals.model_calls,
            )
        _digest_values(digest, len(turn.allocations))
    return digest.digest()


@final
class UsageCollector:
    def __init__(self, index: DashboardIndex, root: Path) -> None:
        self._index = index
        self._root = root
        self._known = index.source_ids()
        self._seen: dict[str, _Signature] = {}

    def refresh(self, now: float) -> None:
        seen: dict[str, _Signature] = {}
        self._index.refresh_sources(
            self._changed_facts(seen, now),
            _removed_sources(self._known, seen),
            observed_at=now,
        )
        self._known = set(seen)
        self._seen = seen

    def _changed_facts(
        self, seen: dict[str, _Signature], now: float
    ) -> Iterable[tuple[str, Iterable[UsageFact]]]:
        for rec in _dashboard_records(self._root, now - 7 * 86400, now):
            key = rec.session_key
            path = Path(rec.transcript_path)
            source = grok_activity_path(path) if rec.host == "grok" else path
            signature = _record_digest(rec), source_stamp(path), source_stamp(source)
            seen[key] = signature
            if self._seen.get(key) != signature:
                yield key, facts(rec)

    def read(self, filters: Mapping[str, str], now: float) -> dict[str, object]:
        window = filters.get("window", "24h")
        group = filters.get("group", "role")
        if not (_is_window(window) and _is_group(group)):
            raise ValueError("invalid usage query")
        query = UsageQuery(
            group=group,
            window=window,
            division=filters.get("division"),
            repo=filters.get("repo"),
            role=filters.get("role"),
            model=filters.get("model"),
            limit=int(filters.get("limit", "50")),
        )
        try:
            result = self._index.query_usage(query, as_of=now)
        except sqlite3.Error as exc:
            raise OSError("Usage index is unavailable") from exc
        data: dict[str, object] = {
            "window": window,
            "total": result.total,
            "items": [asdict(row) for row in result.rows],
            "totals": asdict(result.totals),
            "coverage": {
                host: {metric: asdict(row) for metric, row in metrics.items()}
                for host, metrics in result.coverage.items()
            },
            "rate_version": result.rate_version,
        }
        if group == "context":
            data["top_sessions"] = [asdict(row) for row in result.top_sessions]
        return data


def _removed_sources(known: set[str], seen: Mapping[str, _Signature]) -> Iterable[str]:
    yield from sorted(known - seen.keys())


def _is_window(value: str) -> TypeIs[UsageWindow]:
    return value in {"6h", "24h", "7d"}


def _is_group(value: str) -> TypeIs[UsageGroup]:
    return value in {
        "role",
        "model",
        "role_model",
        "plugin",
        "skill",
        "tool",
        "context",
    }
