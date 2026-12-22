"""Division summary."""

from __future__ import annotations

from dataclasses import dataclass, field

from agent_ops.review_backpressure import PendingReviewCounts


@dataclass(frozen=True)
class DivisionSnapshot:
    """Deterministic status snapshot for one configured division."""

    name: str
    short: str
    workspace: str
    parent: str | None
    repo_count: int
    leader_state: str
    active_runs: tuple[str, ...] = ()
    recent_runs: tuple[str, ...] = ()
    open_briefs: tuple[str, ...] = ()
    pending_handoffs: tuple[str, ...] = ()
    garden_status: str = "missing"
    garden_findings: tuple[str, ...] = ()
    review_briefs: tuple[str, ...] = ()
    linked_briefs: tuple[str, ...] = ()
    unfinished_handoffs: int = 0
    pending_review: PendingReviewCounts = field(default_factory=PendingReviewCounts)
    review_limit: int = 0
    build_stall: str = ""


@dataclass(frozen=True)
class AllDivisionsReport:
    """Consolidated all-division status report for General Staff (`oversee`)."""

    generated_at: float
    herdr_ok: bool
    garden_latest_status: str
    host_findings: tuple[str, ...]
    divisions: tuple[DivisionSnapshot, ...]
    ungrouped_runs: tuple[str, ...]
    stale_or_missing: tuple[str, ...]


def format_age(seconds: float) -> str:
    """Format an elapsed age in seconds into a compact human string."""
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def summary_line(report: AllDivisionsReport) -> str:
    """Build a compact single-line summary for ``oversee.md`` Startup Snapshot."""
    live = sum(1 for d in report.divisions if d.leader_state.startswith("live"))
    sleeping = sum(1 for d in report.divisions if d.leader_state.startswith("sleeping"))
    stopped = len(report.divisions) - live - sleeping
    active = sum(len(d.active_runs) for d in report.divisions) + len(
        report.ungrouped_runs
    )
    brief_n = sum(len(d.open_briefs) for d in report.divisions)
    handoff_n = sum(len(d.pending_handoffs) for d in report.divisions)
    return (
        f"{len(report.divisions)} divisions ({live} live, {sleeping} sleeping, "
        f"{stopped} stopped), {active} active run(s), {brief_n} open brief(s), "
        f"{handoff_n} pending handoff(s), garden {report.garden_latest_status}, "
        f"{sum(d.pending_review.done_unmerged for d in report.divisions)} finished unmerged"
    )


def extract_summary_line(markdown: str) -> str:
    """Read back the embedded ``Summary:`` line from an existing report file."""
    for line in markdown.splitlines():
        if line.startswith("- Summary: "):
            return line.removeprefix("- Summary: ").strip()
    return "available"
