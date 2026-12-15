"""Markdown, summary, and JSON rendering for ``agent_ops.garden_determinism``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable

    from agent_ops.garden_determinism import DeterminismReport
    from agent_ops.garden_determinism_rules import DeterminismHit

_MAX_FLAGGED_ROWS = 15


def _hit_scope(hit: DeterminismHit) -> str:
    parts = [p for p in (hit.division, hit.repo, hit.run_id) if p]
    return " / ".join(parts) if parts else "unscoped"


def render_markdown_section(report: DeterminismReport) -> str:
    """Render the ``## LLM-vs-determinism audit`` Markdown section for garden digests."""
    if not report.hits:
        return ""
    flagged_sessions = len({hit.session_key for hit in report.hits})
    lines = [
        "## LLM-vs-determinism audit",
        "",
        (
            f"- **Pre-scan** (recurrence threshold `>={report.min_occurrences}`): "
            f"{report.sessions_scanned} session(s) scanned "
            f"({report.overseer_sessions} overseer, {report.worker_sessions} worker), "
            f"{flagged_sessions} flagged, {len(report.recurring)} recurring pattern(s)."
        ),
        "",
    ]
    if report.recurring:
        lines.extend(["### Recurring patterns", ""])
        lines.extend(f"- {item.finding_line()}" for item in report.recurring)
        lines.append("")
    lines.extend(
        [
            "### Flagged transcripts",
            "",
            "| Role | Pattern | Host | Scope | Turns | Hits | Transcript |",
            "| --- | --- | --- | --- | ---: | ---: | --- |",
        ]
    )
    for hit in report.hits[:_MAX_FLAGGED_ROWS]:
        name = Path(hit.transcript_path).name if hit.transcript_path else "-"
        lines.append(
            f"| `{hit.role}` | `{hit.pattern}` | `{hit.host}` | "
            f"`{_hit_scope(hit)}` | {hit.turns} | {hit.occurrences} | `{name}` |"
        )
    lines.append("")
    if len(report.hits) > _MAX_FLAGGED_ROWS:
        omitted = len(report.hits) - _MAX_FLAGGED_ROWS
        lines.extend(
            [f"{omitted} more flagged item(s); run agent-ops garden --json", ""]
        )
    return "\n".join(lines)


def append_markdown(base_markdown: str, report: DeterminismReport) -> str:
    """Append the determinism audit Markdown section when flagged hits exist."""
    section = render_markdown_section(report)
    if not section:
        return base_markdown
    return f"{base_markdown.rstrip()}\n\n{section}"


def append_division_digests(
    out_dir: Path,
    names: Iterable[str],
    scope_fn: Callable[[str], Collection[str] | None],
    report: DeterminismReport,
    write_fn: Callable[[Path, str], None],
) -> None:
    """Append division-scoped determinism sections to existing division digests."""
    for div_name in names:
        allowed = set(scope_fn(div_name) or ())
        section = render_markdown_section(report.scoped(allowed))
        dest = out_dir / f"{div_name}.md"
        if section and dest.is_file():
            existing = dest.read_text(encoding="utf-8")
            write_fn(dest, f"{existing.rstrip()}\n\n{section}")


def garden_summary_line(report: DeterminismReport | None) -> str:
    """Return a one-line determinism audit summary for ``agent-ops garden`` stdout."""
    if report is None or not report.hits:
        return ""
    flagged = len({hit.session_key for hit in report.hits})
    return (
        f"determinism: {report.sessions_scanned} scanned "
        f"({report.overseer_sessions} overseer, {report.worker_sessions} worker), "
        f"{flagged} flagged, {len(report.recurring)} recurring\n"
    )


def report_to_dict(report: DeterminismReport) -> dict[str, object]:
    """Serialize ``DeterminismReport`` into a JSON-ready dictionary."""
    return {
        "sessions_scanned": report.sessions_scanned,
        "overseer_sessions": report.overseer_sessions,
        "worker_sessions": report.worker_sessions,
        "min_occurrences": report.min_occurrences,
        "recurring": [item.to_dict() for item in report.recurring],
        "hits": [item.to_dict() for item in report.hits],
    }
