"""Read-only v1 projections over independently sampled dashboard sources."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from threading import Lock
from typing import TYPE_CHECKING, Literal, final

from agent_ops import dashboard_snapshot_glance as glance
from agent_ops.dashboard_snapshot_rows import (
    FIELDS,
    SOURCE,
    detail,
    list_data,
    project_rows,
    timestamp,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from agent_ops.dashboard_snapshot_rows import Choice, Row, Scalar

type UsageQuery = Callable[[Mapping[str, str], float], dict[str, object]]


_FAILURES = {
    "corrupt": "Source data is corrupt",
    "unavailable": "Source is unavailable",
    "collecting": "Collection in progress",
}
FRESHNESS_SECONDS = 45
_BUILDING_SOURCES = ("runs", "dispatches")
_WAITING_SOURCES = ("decisions", "holds")


@dataclass(frozen=True)
class _Sample:
    rows: Mapping[str, tuple[dict[str, Scalar], ...]]
    observed_at: float | None = None
    failure: str | None = None
    choices: Mapping[str, tuple[dict[str, str], ...]] = field(
        default_factory=dict[str, tuple[dict[str, str], ...]]
    )

    def status(self, now: float) -> dict[str, Scalar]:
        reason = self.failure
        state = "loading"
        if self.observed_at is not None:
            fresh = reason is None and 0 <= now - self.observed_at <= FRESHNESS_SECONDS
            state = "ready" if fresh else "stale"
            reason = reason or (
                None if fresh else "Observation falls outside the freshness window"
            )
        elif reason is not None and reason != _FAILURES["collecting"]:
            state = "unavailable"
        return {
            "state": state,
            "reason": reason,
            "observed_at": timestamp(self.observed_at)
            if self.observed_at is not None
            else None,
        }


def _unready(
    samples: Mapping[str, _Sample], now: float, sources: Sequence[str]
) -> list[str]:
    return [name for name in sources if samples[name].status(now)["state"] != "ready"]


@dataclass(frozen=True)
class _Request:
    view: str
    target: str | None
    filters: Mapping[str, str]
    now: float


@final
class DashboardSnapshot:
    """Publish normalized samples from the collector and serve consistent projections."""

    def __init__(self, usage: UsageQuery | None = None) -> None:
        self._lock = Lock()
        self._usage = usage
        self._samples = {source: _Sample({}) for source in SOURCE.values()}

    def observe(
        self,
        source: str,
        rows: Mapping[str, Sequence[Row]],
        now: float,
        *,
        choices: Mapping[str, Sequence[Choice]] | None = None,
    ) -> None:
        """Publish one sample in native queue and tier order, with Staff-attested choices."""
        expected = {view for view in FIELDS if SOURCE[view] == source}
        if source not in self._samples or expected != set(rows):
            raise ValueError("sample must supply exactly the views owned by its source")
        if source != "decisions" and choices is not None:
            raise ValueError("only decisions can have attested choices")
        _ = timestamp(now)
        projected = {view: project_rows(view, items) for view, items in rows.items()}
        attested = {
            target: tuple(dict(choice) for choice in values)
            for target, values in (choices or {}).items()
        }
        with self._lock:
            previous = self._samples[source].observed_at
            if previous is None or now >= previous:
                self._samples[source] = _Sample(projected, now, choices=attested)

    def fail(
        self, source: str, reason: Literal["corrupt", "unavailable", "collecting"]
    ) -> None:
        """Mark a failed observation while retaining the last successful sample."""
        with self._lock:
            self._samples[source] = replace(
                self._samples[source], failure=_FAILURES[reason]
            )

    def _usage_data(
        self, sample: _Sample, filters: Mapping[str, str], now: float
    ) -> dict[str, object]:
        if self._usage is None or sample.observed_at is None:
            return glance.empty_usage(filters)
        return self._usage(filters, now)

    def _overview(
        self, samples: Mapping[str, _Sample], now: float
    ) -> dict[str, object]:
        counts: dict[str, int | None] = {}
        active: Scalar = None
        for view in FIELDS:
            rows = samples[SOURCE[view]].rows.get(view)
            counts[view] = len(rows) if rows is not None else None
            if view == "decisions" and rows is not None:
                active = next(
                    (row["id"] for row in rows if row.get("active") is True), None
                )
        usage = self._usage_data(samples["usage"], {"window": "24h"}, now)
        building, building_total = glance.now_building(
            lambda view: samples[SOURCE[view]].rows.get(view), now
        )
        waiting = glance.waiting_on_you(
            lambda view: samples[SOURCE[view]].rows.get(view), now
        )
        return {
            "now_building": building,
            "now_building_total": building_total,
            "now_building_stale": _unready(samples, now, _BUILDING_SOURCES),
            "waiting_on_you": waiting,
            "waiting_on_you_total": len(waiting),
            "waiting_on_you_stale": _unready(samples, now, _WAITING_SOURCES),
            "counts": counts,
            "active_decision_id": active,
            "usage_24h": usage.get("totals"),
        }

    def _data(
        self, samples: Mapping[str, _Sample], request: _Request
    ) -> dict[str, object] | None:
        if request.view == "overview":
            return self._overview(samples, request.now)
        sample = samples[SOURCE[request.view]]
        if request.view == "usage":
            return self._usage_data(sample, request.filters, request.now)
        rows = sample.rows.get(request.view)
        if request.target is not None:
            choices = (
                sample.choices.get(request.target, ())
                if request.view == "decisions"
                else None
            )
            return detail(rows, request.target, choices)
        return list_data(request.view, rows, request.filters)

    def read(
        self, view: str, target: str | None, filters: Mapping[str, str], now: float
    ) -> dict[str, object] | None:
        with self._lock:
            samples = self._samples.copy()
        data = self._data(samples, _Request(view, target, filters, now))
        if data is None:
            return None
        return {
            "api_version": 1,
            "as_of": timestamp(now),
            "sources": {name: sample.status(now) for name, sample in samples.items()},
            "capabilities": {"writes": False},
            "data": data,
        }


def collect(snapshot: DashboardSnapshot, root: Path, now: float) -> None:
    """Load native sources without coupling this projection module to a live adapter at import."""
    from agent_ops.dashboard_snapshot_live import collect as live_collect

    live_collect(snapshot, root, now)


def refresh_decisions(snapshot: DashboardSnapshot, now: float) -> None:
    """Publish a fresh decision projection without collecting unrelated sources."""
    from agent_ops.dashboard_snapshot_live import refresh_decisions as live_refresh

    live_refresh(snapshot, now)


def dashboard_root() -> Path:
    """Return the native dashboard state root when collection is requested."""
    from agent_ops.dashboard_snapshot_live import dashboard_root as live_root

    return live_root()
