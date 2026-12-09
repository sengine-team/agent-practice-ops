"""Markdown, JSON, and one-line summary rendering for all-division status reports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime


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
        f"{handoff_n} pending handoff(s), garden {report.garden_latest_status}"
    )


def extract_summary_line(markdown: str) -> str:
    """Read back the embedded ``Summary:`` line from an existing report file."""
    for line in markdown.splitlines():
        if line.startswith("- Summary: "):
            return line.removeprefix("- Summary: ").strip()
    return "available"


def _table_row(div: DivisionSnapshot) -> str:
    parent = f" (under `{div.parent}`)" if div.parent else ""
    label = f"`{div.workspace}` {div.name}{parent}"
    runs_col = str(len(div.active_runs)) if div.active_runs else "0"
    if div.recent_runs:
        runs_col = f"{runs_col} (+{len(div.recent_runs)} recent)"
    briefs_col = str(len(div.open_briefs)) if div.open_briefs else "0"
    ho_col = str(len(div.pending_handoffs)) if div.pending_handoffs else "0"
    return (
        f"| {label} | {div.leader_state} | {runs_col} | {briefs_col} | "
        f"{ho_col} | {div.garden_status} |"
    )


def _needs_detail(div: DivisionSnapshot) -> bool:
    return bool(
        div.active_runs
        or div.recent_runs
        or div.open_briefs
        or div.pending_handoffs
        or div.garden_findings
    )


def _detail_lines(div: DivisionSnapshot) -> list[str]:
    out = [f"### `{div.workspace}` — {div.name} ({div.repo_count} repo(s))"]
    if div.active_runs:
        out.append("- Active runs: " + "; ".join(div.active_runs))
    if div.recent_runs:
        out.append("- Recent runs (24h): " + "; ".join(div.recent_runs))
    if div.open_briefs:
        out.append("- Open briefs: " + "; ".join(div.open_briefs[:3]))
    if div.pending_handoffs:
        out.append("- Pending handoffs: " + "; ".join(div.pending_handoffs[:3]))
    if div.garden_findings:
        out.append("- Garden findings: " + "; ".join(div.garden_findings[:2]))
    out.append("")
    return out


def render_markdown(report: AllDivisionsReport) -> str:
    """Render ``report`` as a deterministic Markdown status document."""
    stamp = datetime.fromtimestamp(report.generated_at, tz=UTC).strftime(
        "%Y-%m-%d %H:%M UTC"
    )
    lines = [
        f"# All-Divisions Status Report ({stamp})",
        "",
        f"- Summary: {summary_line(report)}",
        f"- Herdr: {'connected' if report.herdr_ok else 'unavailable'}",
        f"- Garden latest digest: {report.garden_latest_status}",
        "",
    ]
    if not report.divisions:
        lines.append("No divisions configured in `~/.config/agent-ops/config.toml`.")
        lines.append("")
    else:
        lines.extend(
            [
                "## Overview",
                "",
                "| Division | Leader | Active runs | Open briefs | Pending handoffs | Garden |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        lines.extend(_table_row(div) for div in report.divisions)
        lines.append("")
    detailed = [div for div in report.divisions if _needs_detail(div)]
    if detailed:
        lines.extend(["## Divisions needing attention", ""])
        for div in detailed:
            lines.extend(_detail_lines(div))
    if report.host_findings or report.ungrouped_runs:
        lines.extend(["## Host & ungrouped", ""])
        lines.extend(f"- Host finding: {item}" for item in report.host_findings[:5])
        lines.extend(f"- Ungrouped run: {item}" for item in report.ungrouped_runs[:5])
        lines.append("")
    lines.extend(["## Stale or missing sources", ""])
    if report.stale_or_missing:
        lines.extend(f"- {item}" for item in report.stale_or_missing)
    else:
        lines.append("- None — all status sources present and fresh.")
    lines.append("")
    return "\n".join(lines)


def report_to_dict(report: AllDivisionsReport) -> dict[str, object]:
    """Serialize ``report`` to a JSON-compatible dictionary."""
    return {
        "generated_at": report.generated_at,
        "summary": summary_line(report),
        "herdr_ok": report.herdr_ok,
        "garden_latest_status": report.garden_latest_status,
        "host_findings": list(report.host_findings),
        "ungrouped_runs": list(report.ungrouped_runs),
        "stale_or_missing": list(report.stale_or_missing),
        "divisions": [
            {
                "name": d.name,
                "short": d.short,
                "workspace": d.workspace,
                "parent": d.parent,
                "repo_count": d.repo_count,
                "leader_state": d.leader_state,
                "active_runs": list(d.active_runs),
                "recent_runs": list(d.recent_runs),
                "open_briefs": list(d.open_briefs),
                "pending_handoffs": list(d.pending_handoffs),
                "garden_status": d.garden_status,
                "garden_findings": list(d.garden_findings),
            }
            for d in report.divisions
        ],
    }
