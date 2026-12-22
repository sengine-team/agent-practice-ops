"""Brief list rows."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import brief_records, divisions, list_format

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

    from agent_ops.brief_records import Brief
    from agent_ops.list_format import BriefFilterResult, BriefListPolicy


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


def _brief_row(
    item: Brief,
    filtered: BriefFilterResult,
    policy: BriefListPolicy,
    full: bool,
    evidence: brief_records.WorkEvidence | None,
) -> str:
    status = evidence.classify(item) if evidence else item.status
    preview = list_format.preview_text(item.summary, full=full)
    repeats = filtered.collapsed_counts.get(item.id, 1)
    dup_tag = f" (+{repeats - 1} earlier)" if repeats > 1 else ""
    return (
        f"{item.id} [{item.division} | {item.severity} | {status}] "
        f"{'completion conflict ' if policy.selected == 'open' and item.resolved is not None else ''}"
        f"{item.handoff_id + ' ' if item.handoff_id else ''}"
        f"{'source=' + item.source_division + ' ' if item.source_division else ''}"
        f"{item.title}{dup_tag} — {preview}"
    )


def _format_brief_lines(
    page: tuple[Sequence[Brief], int],
    filtered: BriefFilterResult,
    policy: BriefListPolicy,
    full: bool,
    evidence: brief_records.WorkEvidence | None,
) -> list[str]:
    shown, total = page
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
    lines = [_brief_row(item, filtered, policy, full, evidence) for item in shown]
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
        help="cross-division General Staff work view",
    )
    _ = list_cmd.add_argument(
        "--include-heartbeats",
        action="store_true",
        help="include 'Dispatched worker ended a turn' heartbeat briefs",
    )
    _ = list_cmd.add_argument(
        "--status", choices=("open", "resolved", "review", "linked", "history")
    )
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
    _ = list_cmd.add_argument("--offset", type=list_format.non_negative_int, default=0)
    list_format.add_bounded_list_args(list_cmd)
    _ = list_cmd.add_argument(
        "--json", dest="json_out", action="store_true", help="emit JSON"
    )


def render_brief_list(
    raw_items: list[Brief],
    policy: BriefListPolicy,
    view: list_format.ListView,
    *,
    evidence: brief_records.WorkEvidence | None = None,
) -> list[str]:
    """Filter, slice, and render briefs into JSON or bounded text lines."""
    filtered = list_format.filter_context_briefs(
        raw_items,
        include_heartbeats=policy.include_heartbeats
        or policy.unfiltered
        or evidence is not None,
        actionable_only=evidence is None
        and policy.actionable_only
        and not policy.unfiltered,
        collapse_duplicates=evidence is None and not policy.unfiltered,
    )
    shown, total = list_format.slice_newest(
        filtered.items[view.offset :], limit=view.limit, show_all=view.show_all
    )
    if view.json_out:
        rows = [
            {
                **b.to_dict(),
                **({"work_status": evidence.classify(b)} if evidence else {}),
            }
            for b in shown
        ]
        return [
            json.dumps(
                {
                    "briefs": rows,
                    "total": len(filtered.items),
                    "offset": view.offset,
                    "incomplete": evidence.incomplete if evidence else (),
                },
                indent=2,
            )
        ]
    return _format_brief_lines((shown, total), filtered, policy, view.full, evidence)


def actionable_briefs(open_briefs: list[Brief]) -> BriefFilterResult:
    """Keep all classified open rows, including explicit info actions."""
    return list_format.filter_context_briefs(
        open_briefs,
        include_heartbeats=True,
        actionable_only=False,
        collapse_duplicates=False,
    )
