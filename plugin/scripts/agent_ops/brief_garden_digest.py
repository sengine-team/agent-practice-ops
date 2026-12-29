"""Brief garden digest."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import brief_records, divisions, list_format

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.brief_records import Brief
    from agent_ops.list_format import BriefFilterResult

from agent_ops.brief_list_rows import actionable_briefs

MAX_DIGEST_BRIEFS_PER_DIV = 25

MAX_DIGEST_FINDINGS = 50


def _collapse_findings(findings: list[str]) -> list[str]:
    counts: dict[str, int] = {}
    order: list[str] = []
    for line in findings:
        if line not in counts:
            order.append(line)
            counts[line] = 1
        else:
            counts[line] += 1
    return [f"{line} (x{counts[line]})" if counts[line] > 1 else line for line in order]


def _collapse_superseded(items: list[Brief]) -> tuple[list[Brief], dict[str, int]]:
    """Keep the newest ready-work brief per division and key, and one of each deferral.

    Each dispatch keeps its own deferral record, because its merge looks it up by
    run ID, so identical ones are folded here instead of in the store.
    """
    covered: dict[str, int] = {}
    owner: dict[tuple[str, ...], str] = {}
    for brief in sorted(items, key=lambda b: b.created, reverse=True):
        if brief.is_ready_work:
            key: tuple[str, ...] = (
                "ready",
                brief.division,
                brief.ready_work_key or "",
            )
        elif brief.is_integration_blocker:
            summary = " ".join(brief.summary.split())
            key = ("deferral", brief.division, brief.repo, brief.title, summary)
        else:
            key = ("one", brief.id)
        first = owner.setdefault(key, brief.id)
        covered[first] = covered.get(first, 0) + 1
    return [b for b in items if b.id in covered], {
        k: v for k, v in covered.items() if v > 1
    }


def division_heading(name: str, loaded: Mapping[str, divisions.Division]) -> str:
    div = loaded.get(name)
    if div is None:
        return f"`{name}`"
    parent_note = f" (under `{div.parent}`)" if div.parent else ""
    return f"`{div.name}` (`{divisions.workspace_label(div)}`){parent_note}"


def _render_brief_sections(
    filtered: BriefFilterResult, loaded: Mapping[str, divisions.Division]
) -> list[str]:
    if not filtered.items:
        return []
    lines = ["## Division briefs", ""]
    by_div: dict[str, list[Brief]] = {}
    for item in filtered.items:
        by_div.setdefault(item.division, []).append(item)
    for div_name in sorted(by_div):
        div_items = sorted(
            by_div[div_name], key=lambda b: -brief_records.SEVERITIES.index(b.severity)
        )
        lines.append(f"### {division_heading(div_name, loaded)}")
        for item in div_items[:MAX_DIGEST_BRIEFS_PER_DIV]:
            repeats = filtered.collapsed_counts.get(item.id, 1)
            dup = f" (+{repeats - 1} earlier)" if repeats > 1 else ""
            preview = list_format.preview_text(item.summary)
            lines.append(
                f"- [{item.severity}] **{item.title}**{dup} ({item.id}): {preview}"
            )
        extra_count = len(div_items) - MAX_DIGEST_BRIEFS_PER_DIV
        if extra_count > 0:
            lines.append(
                f"- ... {extra_count:,} lower-severity or older actionable brief(s) omitted "
                f"(run `agent-ops brief list --division {div_name}`)"
            )
        lines.append("")
    return lines


def _render_system_section(collapsed_sys: list[str]) -> list[str]:
    if not collapsed_sys:
        return []
    lines = [
        "## System & repo findings",
        "",
        *(f"- {finding}" for finding in collapsed_sys[:MAX_DIGEST_FINDINGS]),
    ]
    extra_sys = len(collapsed_sys) - MAX_DIGEST_FINDINGS
    if extra_sys > 0:
        lines.append(f"- ... {extra_sys:,} additional finding(s) omitted")
    lines.append("")
    return lines


def render_garden_markdown(
    day: str,
    since: str,
    open_briefs: list[Brief],
    system_findings: list[str],
    loaded: Mapping[str, divisions.Division],
) -> str:
    """Render a bounded, deduplicated garden digest Markdown document."""
    lines = [f"# Agent garden digest ({day}, window {since})", ""]
    current, covered = _collapse_superseded(open_briefs)
    base = actionable_briefs(current)
    filtered = replace(
        base,
        collapsed_counts={**base.collapsed_counts, **covered},
        omitted_superseded=base.omitted_superseded + len(open_briefs) - len(current),
    )
    collapsed_sys = _collapse_findings(system_findings)
    omitted_notes = filtered.omitted_notes()
    if not filtered.items and not collapsed_sys:
        suffix = (
            f" ({', '.join(omitted_notes)} brief(s) omitted)" if omitted_notes else ""
        )
        lines.append(f"No actionable findings{suffix}.")
        return "\n".join(lines) + "\n"
    if omitted_notes:
        lines.extend(
            [
                f"Summary: {len(filtered.items):,} actionable brief(s), "
                f"{len(collapsed_sys):,} system finding(s) "
                f"({', '.join(omitted_notes)} omitted).",
                "",
            ]
        )
    lines.extend(_render_brief_sections(filtered, loaded))
    lines.extend(_render_system_section(collapsed_sys))
    return "\n".join(lines)
