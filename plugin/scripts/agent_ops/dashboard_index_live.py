"""Refresh the derived index from Agent Ops' normalized session telemetry."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs, final

from agent_ops import token_usage
from agent_ops.dashboard_index_facts import facts
from agent_ops.dashboard_index_types import (
    UsageFact,
    UsageGroup,
    UsageQuery,
    UsageWindow,
)
from agent_ops.usage_events_io import grok_activity_path

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.dashboard_index import DashboardIndex


def _stamp(path: Path) -> tuple[int, ...]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


type _Signature = tuple[token_usage.SessionRecord, tuple[int, ...], tuple[int, ...]]


@final
class UsageCollector:
    def __init__(self, index: DashboardIndex, root: Path) -> None:
        self._index = index
        self._root = root
        self._known = index.source_ids()
        self._seen: dict[str, _Signature] = {}

    def refresh(self, now: float) -> None:
        records = token_usage.load_session_records(
            now - 7 * 86400, state_dir=self._root, now=now
        )
        seen: dict[str, _Signature] = {}
        changed: dict[str, tuple[UsageFact, ...]] = {}
        for rec in records:
            key = rec.session_key
            path = Path(rec.transcript_path)
            source = grok_activity_path(path) if rec.host == "grok" else path
            signature = rec, _stamp(path), _stamp(source)
            seen[key] = signature
            if self._seen.get(key) != signature:
                changed[key] = tuple(facts(rec))
        removed = self._known - seen.keys()
        if changed or removed:
            self._index.refresh_sources(changed, sorted(removed), observed_at=now)
            self._known = set(seen)
            self._seen = seen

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
