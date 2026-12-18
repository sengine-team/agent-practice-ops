"""Refresh the derived index from Agent Ops' normalized session telemetry."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict
from typing import TYPE_CHECKING, TypeIs, final

from agent_ops.dashboard_index_stamps import ScanContext, scan_sources
from agent_ops.dashboard_index_types import (
    UsageGroup,
    UsageQuery,
    UsageWindow,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.dashboard_index import DashboardIndex


@final
class UsageCollector:
    def __init__(self, index: DashboardIndex, root: Path) -> None:
        self._index = index
        self._root = root
        self._known = index.source_ids()

    def refresh(self, now: float) -> None:
        result = scan_sources(
            self._root,
            ScanContext(self._index, now - 7 * 86400, now),
        )
        self._index.refresh_sources(
            result.changed,
            _removed_sources(self._known, result.seen),
            observed_at=now,
        )
        self._known = set(result.seen)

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


def _removed_sources(known: set[str], seen: frozenset[str]) -> tuple[str, ...]:
    return tuple(sorted(known - seen))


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
