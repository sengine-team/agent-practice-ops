"""Briefs closed inside a Garden window: lookup and their digest section."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import brief_list_view, briefs

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops import divisions


def render_markdown(
    day: str,
    since: str,
    briefs_in_window: Sequence[briefs.Brief],
    system_findings: list[str],
    loaded: Mapping[str, divisions.Division],
) -> str:
    """Render the digest; briefs resolved in the window are listed apart."""
    evidence = briefs.work_evidence()
    open_items = [b for b in briefs_in_window if evidence.classify(b) == "open"]
    closed = sorted(
        (b for b in briefs_in_window if evidence.classify(b) == "resolved"),
        key=lambda b: b.resolved or 0.0,
        reverse=True,
    )
    md = brief_list_view.render_garden_markdown(
        day, since, open_items, system_findings, loaded
    )
    review_count = sum(evidence.classify(b) == "review" for b in briefs_in_window)
    if review_count:
        md += f"\n{review_count:,} brief(s) need review. See `agent-ops brief list --status review`.\n"
    if not closed:
        return md
    cap = brief_list_view.MAX_DIGEST_FINDINGS
    lines = [md.rstrip(), "", "## Closed in this window", ""]
    lines.extend(
        f"- [{b.severity}] `{b.division}` **{b.title}** ({b.id})" for b in closed[:cap]
    )
    if len(closed) > cap:
        lines.append(f"- ... {len(closed) - cap:,} more closed brief(s) omitted")
    return "\n".join([*lines, ""])


def resolved_since(
    division: str | None, cutoff: float, loaded: Mapping[str, divisions.Division]
) -> tuple[briefs.Brief, ...]:
    """Return briefs resolved at or after ``cutoff``, for the closed list."""
    return tuple(
        item
        for item in briefs.list_briefs(
            division, divisions=loaded, include_resolved=True
        )
        if item.resolved is not None and item.resolved >= cutoff
    )


def with_closed(
    open_briefs: Sequence[briefs.Brief],
    division: divisions.Division | None,
    cutoff: float,
    loaded: Mapping[str, divisions.Division],
) -> list[briefs.Brief]:
    """Return the open briefs followed by those resolved since ``cutoff``."""
    name = division.name if division else None
    return [*open_briefs, *resolved_since(name, cutoff, loaded)]
