"""Markdown, JSON, and one-line summary rendering for all-division status reports."""

from __future__ import annotations

from datetime import UTC, datetime

from agent_ops.division_summary import AllDivisionsReport as AllDivisionsReport
from agent_ops.division_summary import DivisionSnapshot as DivisionSnapshot
from agent_ops.division_summary import extract_summary_line as extract_summary_line
from agent_ops.division_summary import format_age as format_age
from agent_ops.division_summary import summary_line as summary_line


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
        f"{ho_col} | {div.pending_review.total} | {div.garden_status} |"
    )


def _needs_detail(div: DivisionSnapshot) -> bool:
    return any(
        (
            div.active_runs,
            div.recent_runs,
            div.build_stall,
            div.pending_review.total,
            div.review_briefs,
            div.linked_briefs,
            div.open_briefs,
            div.pending_handoffs,
            div.garden_findings,
        )
    )


def _detail_lines(div: DivisionSnapshot) -> list[str]:
    out = [f"### `{div.workspace}` — {div.name} ({div.repo_count} repo(s))"]
    if div.active_runs:
        out.append("- Active runs: " + "; ".join(div.active_runs))
    if div.recent_runs:
        out.append("- Recent runs (24h): " + "; ".join(div.recent_runs))
    if div.build_stall:
        out.append(f"- Build stall {div.build_stall}")
    review = div.pending_review
    if review.total:
        out.append(
            f"- Review load includes {review.done_unmerged} finished unmerged, {review.in_flight} in flight and {review.open_review_briefs} review briefs. Limit {div.review_limit or 'off'}."
        )
        if review.done_unmerged:
            out.append(
                "- Have the owning lead resolve completed reviews alongside independent builds."
            )
    if div.review_briefs:
        out.append(
            f"- {len(div.review_briefs)} briefs need review (`brief list --status review --division {div.name}`)"
        )
    if div.linked_briefs:
        out.append("- Linked briefs: " + "; ".join(div.linked_briefs[:3]))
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
                "| Division | Leader | Active runs | Open briefs | Pending handoffs | Review load | Garden |",
                "| --- | --- | --- | --- | --- | --- | --- |",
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
                "build_stall": d.build_stall or None,
                "pending_review": {
                    "done_unmerged": d.pending_review.done_unmerged,
                    "in_flight": d.pending_review.in_flight,
                    "open_review_briefs": d.pending_review.open_review_briefs,
                    "total": d.pending_review.total,
                    "limit": d.review_limit or None,
                },
                "review_briefs": list(d.review_briefs),
                "linked_briefs": list(d.linked_briefs),
                "unfinished_handoffs": d.unfinished_handoffs,
                "open_work": len(d.open_briefs) + d.unfinished_handoffs,
                "pending_handoffs": list(d.pending_handoffs),
                "garden_status": d.garden_status,
                "garden_findings": list(d.garden_findings),
            }
            for d in report.divisions
        ],
    }
