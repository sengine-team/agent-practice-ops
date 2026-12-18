"""Context-filtered brief list and garden digest rendering."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import brief_records, divisions
from agent_ops import list_format as list_format

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

    from agent_ops.brief_records import Brief
    from agent_ops.list_format import BriefFilterResult, BriefListPolicy

MAX_DIGEST_BRIEFS_PER_DIV = 25
MAX_DIGEST_FINDINGS = 50


def resolve_scope(
    division: str,
    *,
    bypass_env: bool,
    loaded: dict[str, divisions.Division],
) -> str | None:
    raw = division.strip()
    if not raw and not bypass_env:
        raw = list_format.env_division()
    if not raw:
        return None
    matched = divisions.find_division(raw, loaded)
    return matched.name if matched is not None else raw


def _brief_noun(selected: str, actionable: bool) -> str:
    if actionable:
        return "actionable briefs"
    return "briefs" if selected == "all" else f"{selected} briefs"


def _format_brief_lines(
    shown: Sequence[Brief],
    total: int,
    filtered: BriefFilterResult,
    policy: BriefListPolicy,
    full: bool,
) -> list[str]:
    noun = _brief_noun(
        policy.selected, policy.actionable_only and not policy.unfiltered
    )
    notes = filtered.omitted_notes()
    if not shown:
        footer = list_format.summary_footer(0, 0, noun, omitted_notes=notes)
        if footer is not None:
            return [footer]
        return [
            "No matching briefs." if policy.has_explicit_filter else "No open briefs."
        ]
    lines: list[str] = []
    for item in shown:
        preview = list_format.preview_text(item.summary, full=full)
        repeats = filtered.collapsed_counts.get(item.id, 1)
        dup_tag = f" (+{repeats - 1} earlier)" if repeats > 1 else ""
        lines.append(
            f"{item.id} [{item.division} | {item.severity} | {item.status}] "
            f"{item.title}{dup_tag} — {preview}"
        )
    if footer := list_format.summary_footer(
        len(shown), total, noun, omitted_notes=notes
    ):
        lines.append(footer)
    return lines


def configure_brief_list_parser(list_cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops brief list`` arguments."""
    _ = list_cmd.add_argument(
        "--division",
        default="",
        help="filter to one division (defaults to AGENT_OPS_DIVISION when set)",
    )
    _ = list_cmd.add_argument(
        "--for-oversee",
        action="store_true",
        help="cross-division General Staff view (actionable blockers and decisions only)",
    )
    _ = list_cmd.add_argument(
        "--include-heartbeats",
        action="store_true",
        help="include 'Dispatched worker ended a turn' heartbeat briefs",
    )
    _ = list_cmd.add_argument("--status", choices=("open", "resolved"))
    _ = list_cmd.add_argument(
        "--severity",
        type=brief_records.parse_severity_filter,
        metavar="LEVEL[,LEVEL...]",
        help="filter by info, decision, or blocker",
    )
    _ = list_cmd.add_argument(
        "--all",
        dest="include_resolved",
        action="store_true",
        help="include resolved, heartbeats, routine info, duplicates, and disable limit",
    )
    list_format.add_bounded_list_args(list_cmd)
    _ = list_cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit JSON"
    )


def render_brief_list(
    raw_items: list[Brief],
    policy: BriefListPolicy,
    view: list_format.ListView,
) -> list[str]:
    """Filter, slice, and render briefs into JSON or bounded text lines."""
    filtered = list_format.filter_context_briefs(
        raw_items,
        include_heartbeats=policy.include_heartbeats or policy.unfiltered,
        actionable_only=policy.actionable_only and not policy.unfiltered,
        collapse_duplicates=not policy.unfiltered,
    )
    shown, total = list_format.slice_newest(
        filtered.items, limit=view.limit, show_all=view.show_all
    )
    if view.json_out:
        return [json.dumps({"briefs": [b.to_dict() for b in shown]}, indent=2)]
    return _format_brief_lines(shown, total, filtered, policy, view.full)


def actionable_briefs(open_briefs: list[Brief]) -> BriefFilterResult:
    """Filter open briefs to actionable current blockers and decisions for digests."""
    return list_format.filter_context_briefs(
        open_briefs,
        include_heartbeats=False,
        actionable_only=True,
        collapse_duplicates=True,
    )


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


def _division_heading(name: str, loaded: Mapping[str, divisions.Division]) -> str:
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
        lines.append(f"### {_division_heading(div_name, loaded)}")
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
    filtered = actionable_briefs(open_briefs)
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
