"""Grouping, outlier detection, and JSON serialization for token telemetry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.token_usage_types import UsagePolicy
from agent_ops.usage_breakdown_values import TokenBuckets, combine_buckets

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.token_usage_types import SessionRecord


@dataclass(frozen=True)
class GroupSummary:
    """Aggregated token & cache metrics for one group (division, repo, run, host, model)."""

    sessions: int
    turns: int
    model_calls: int
    buckets: TokenBuckets

    def to_dict(self) -> dict[str, object]:
        return {
            "sessions": self.sessions,
            "turns": self.turns,
            "model_calls": self.model_calls,
            **self.buckets.to_dict(),
        }


@dataclass(frozen=True)
class OutlierFinding:
    """One multi-turn session whose cache hit rate fell below the configured threshold."""

    session_key: str
    host: str
    model: str
    division: str
    repo: str
    run_id: str
    unit_id: str
    turns: int
    model_calls: int
    buckets: TokenBuckets
    threshold: float
    transcript_path: str

    def scope_label(self) -> str:
        run_part = f"{self.run_id}:{self.unit_id}" if self.unit_id else self.run_id
        parts = [p for p in (self.division, self.repo, run_part) if p]
        return " | ".join(parts) if parts else "unscoped"

    def finding_line(self) -> str:
        pct = self.buckets.cache_hit_rate * 100.0
        thresh = self.threshold * 100.0
        model_part = f"/{self.model}" if self.model else ""
        return (
            f"cache-efficiency: low hit rate {pct:.1f}% (<{thresh:.0f}%) on "
            f"{self.host}{model_part} [{self.scope_label()}] "
            f"({self.turns} turns, {self.buckets.uncached_input:,} uncached / "
            f"{self.buckets.total_input:,} total input)"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "session_key": self.session_key,
            "host": self.host,
            "model": self.model,
            "division": self.division,
            "repo": self.repo,
            "run_id": self.run_id,
            "unit_id": self.unit_id,
            "turns": self.turns,
            "model_calls": self.model_calls,
            "threshold": self.threshold,
            "transcript_path": self.transcript_path,
            **self.buckets.to_dict(),
        }


@dataclass(frozen=True)
class UsageReport:
    """Complete token & cache-efficiency summary across all grouping dimensions."""

    since: str
    threshold: float
    min_turns: int
    totals: GroupSummary
    by_division: dict[str, GroupSummary]
    by_repo: dict[str, GroupSummary]
    by_run: dict[str, GroupSummary]
    by_host: dict[str, GroupSummary]
    by_model: dict[str, GroupSummary]
    outliers: tuple[OutlierFinding, ...]
    sessions: tuple[SessionRecord, ...]


def _summarize(records: Sequence[SessionRecord]) -> GroupSummary:
    return GroupSummary(
        sessions=len(records),
        turns=sum(r.turn_count for r in records),
        model_calls=sum(r.model_calls for r in records),
        buckets=combine_buckets(r.cumulative for r in records),
    )


def _group_by(
    records: Sequence[SessionRecord], key_fn: Callable[[SessionRecord], str]
) -> dict[str, GroupSummary]:
    grouped: dict[str, list[SessionRecord]] = {}
    for rec in records:
        grouped.setdefault(key_fn(rec), []).append(rec)
    return {name: _summarize(grouped[name]) for name in sorted(grouped)}


def _run_key(rec: SessionRecord) -> str:
    if rec.run_id and rec.unit_id:
        return f"{rec.run_id}:{rec.unit_id}"
    return rec.run_id or "adhoc"


def _find_outliers(
    records: Sequence[SessionRecord], policy: UsagePolicy
) -> tuple[OutlierFinding, ...]:
    found: list[OutlierFinding] = []
    for rec in records:
        if (
            rec.effective_turns < policy.min_turns
            or rec.cumulative.total_input <= 0
            or rec.cumulative.cache_hit_rate >= policy.cache_hit_threshold
        ):
            continue
        found.append(
            OutlierFinding(
                session_key=rec.session_key,
                host=rec.host,
                model=rec.model,
                division=rec.division,
                repo=rec.repo,
                run_id=rec.run_id,
                unit_id=rec.unit_id,
                turns=rec.turn_count,
                model_calls=rec.model_calls,
                buckets=rec.cumulative,
                threshold=policy.cache_hit_threshold,
                transcript_path=rec.transcript_path,
            )
        )
    found.sort(key=lambda o: (o.buckets.cache_hit_rate, -o.buckets.uncached_input))
    return tuple(found)


def build_report(
    records: Sequence[SessionRecord], *, since: str, policy: UsagePolicy
) -> UsageReport:
    """Aggregate session records into grouped summaries and low-cache-hit outliers."""
    ordered = tuple(records)
    return UsageReport(
        since=since,
        threshold=policy.cache_hit_threshold,
        min_turns=policy.min_turns,
        totals=_summarize(ordered),
        by_division=_group_by(ordered, lambda r: r.division or "unassigned"),
        by_repo=_group_by(ordered, lambda r: r.repo or "unknown"),
        by_run=_group_by(ordered, _run_key),
        by_host=_group_by(ordered, lambda r: r.host or "unknown"),
        by_model=_group_by(ordered, lambda r: r.model or "unknown"),
        outliers=_find_outliers(ordered, policy),
        sessions=ordered,
    )


def report_to_dict(
    report: UsageReport, *, include_turns: bool = False
) -> dict[str, object]:
    """Serialize ``UsageReport`` into a JSON-ready dictionary."""
    return {
        "since": report.since,
        "threshold": report.threshold,
        "min_turns": report.min_turns,
        "totals": report.totals.to_dict(),
        "by_division": {k: v.to_dict() for k, v in report.by_division.items()},
        "by_repo": {k: v.to_dict() for k, v in report.by_repo.items()},
        "by_run": {k: v.to_dict() for k, v in report.by_run.items()},
        "by_host": {k: v.to_dict() for k, v in report.by_host.items()},
        "by_model": {k: v.to_dict() for k, v in report.by_model.items()},
        "outliers": [item.to_dict() for item in report.outliers],
        "sessions": [
            rec.to_dict(include_turns=include_turns) for rec in report.sessions
        ],
    }


def collect_outlier_findings(
    report: UsageReport, by_div: dict[str, list[str]]
) -> list[str]:
    """Return outlier finding lines and record each under its division in ``by_div``."""
    lines: list[str] = []
    for item in report.outliers:
        line = item.finding_line()
        lines.append(line)
        by_div.setdefault(item.division or "general", []).append(line)
    return lines


def scoped_report(report: UsageReport, division_names: set[str]) -> UsageReport:
    """Return a ``UsageReport`` scoped to ``division_names``."""
    policy = UsagePolicy(report.threshold, report.min_turns)
    subset = [rec for rec in report.sessions if rec.division in division_names]
    return build_report(subset, since=report.since, policy=policy)
