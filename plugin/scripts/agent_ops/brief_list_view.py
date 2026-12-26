"""Context-filtered brief list and garden digest rendering."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import brief_records
from agent_ops import list_format as list_format

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.brief_records import Brief

from agent_ops.brief_garden_digest import (
    MAX_DIGEST_BRIEFS_PER_DIV as MAX_DIGEST_BRIEFS_PER_DIV,
)
from agent_ops.brief_garden_digest import MAX_DIGEST_FINDINGS as MAX_DIGEST_FINDINGS
from agent_ops.brief_garden_digest import (
    render_garden_markdown as render_garden_markdown,
)
from agent_ops.brief_list_rows import actionable_briefs as actionable_briefs
from agent_ops.brief_list_rows import (
    configure_brief_list_parser as configure_brief_list_parser,
)
from agent_ops.brief_list_rows import render_brief_list as render_brief_list
from agent_ops.brief_list_rows import resolve_scope as resolve_scope


def _review_reason(item: Brief, evidence: brief_records.WorkEvidence) -> str | None:
    if item.work or item.handoff_id or item.has_hold:
        return "hold, invalid disposition or missing handoff"
    if evidence.incomplete:
        return "incomplete evidence"
    if item.run_id and item.run_id in evidence.protected:
        return "active hold on dispatch"
    return None


def _consolidation(item: Brief, known: Mapping[str, Brief]) -> tuple[str, str] | None:
    if not item.merged_into:
        return None
    winner = known.get(item.merged_into)
    if (
        winner
        and winner.id != item.id
        and winner.division == item.division
        and not winner.merged_into
    ):
        return "superseded", f"consolidated into {winner.id}"
    return "review", "missing or conflicting consolidation target"


def _merged_receipt(item: Brief, merged: Mapping[tuple[str, str], str]) -> str | None:
    repo = merged.get((item.division, item.run_id))
    if repo and item.repo and item.repo in (repo, repo.rstrip("/").rsplit("/", 1)[-1]):
        return brief_records.receipt_commit(item)
    return None


def _proposal(
    item: Brief,
    evidence: brief_records.WorkEvidence,
    known: Mapping[str, Brief],
    merged: Mapping[tuple[str, str], str],
) -> tuple[str, str]:
    state = evidence.classify(item)
    if state == "open":
        if item.id in evidence.protected:
            return "open", "active decision or hold"
        return "open", "explicit action" if item.work == "action" else item.severity
    if state == "linked":
        return state, item.handoff_id
    if state == "history":
        return state, "explicit history"
    if state == "review" and (reason := _review_reason(item, evidence)):
        return "review", reason
    return _receipt_proposal(item, state, known, merged)


def _receipt_proposal(
    item: Brief,
    state: str,
    known: Mapping[str, Brief],
    merged: Mapping[tuple[str, str], str],
) -> tuple[str, str]:
    if consolidation := _consolidation(item, known):
        return consolidation
    if state == "resolved":
        return state, "completion recorded"
    if commit := _merged_receipt(item, merged):
        return "history", f"pass receipt {commit} for merged dispatch {item.run_id}"
    return "review", "no conclusive disposition"


def reconcile(
    items: Sequence[Brief],
    evidence: brief_records.WorkEvidence,
    merged: Mapping[tuple[str, str], str],
    view: list_format.ListView,
) -> str:
    """Show proposals for the full scope before paging. Never alter a brief."""
    counts: dict[str, int] = {}
    known = {item.id: item for item in items}
    rows: list[dict[str, str]] = []
    for item in sorted(items, key=lambda row: (-row.created, row.id)):
        proposed, reason = _proposal(item, evidence, known, merged)
        counts[proposed] = counts.get(proposed, 0) + 1
        rows.append(
            {
                "id": item.id,
                "division": item.division,
                "current": evidence.classify(item),
                "proposed": proposed,
                "reason": reason,
                "title": item.title,
            }
        )
    page, _ = list_format.slice_newest(rows[view.offset :], limit=view.limit)
    if view.json_out:
        return json.dumps(
            {
                "preview": True,
                "counts": counts,
                "total": len(rows),
                "offset": view.offset,
                "incomplete": evidence.incomplete,
                "briefs": page,
            },
            sort_keys=True,
        )
    lines = [
        "Read-only proposals for " + str(len(rows)) + " briefs",
        ", ".join(f"{name} {count}" for name, count in sorted(counts.items())),
    ]
    if evidence.incomplete:
        lines.append("Incomplete evidence from " + ", ".join(evidence.incomplete))
    lines.extend(
        f"{r['id']} [{r['division']}] {r['current']} -> {r['proposed']} ({r['reason']}) {r['title']}"
        for r in page
    )
    return "\n".join(lines)


def is_routine_review(item: Brief, evidence: brief_records.WorkEvidence) -> bool:
    """True for a non-hold info brief in review that is safe to mark history."""
    unprotected_run = not item.run_id or item.run_id not in evidence.protected
    return all(
        (
            not evidence.incomplete,
            evidence.classify(item) == "review",
            item.severity == "info",
            item.resolved is None,
            not item.work,
            not item.handoff_id,
            not item.merged_into,
            not item.needs_attention,
            item.id not in evidence.protected,
            unprotected_run,
        )
    )


def reconcile_apply_ids(
    items: Sequence[Brief], evidence: brief_records.WorkEvidence
) -> dict[str, list[str]]:
    """Group routine [info | review] brief IDs by division for history promotion."""
    grouped: dict[str, list[str]] = {}
    for item in (b for b in items if is_routine_review(b, evidence)):
        grouped.setdefault(item.division, []).append(item.id)
    return grouped


def format_reconcile_apply(
    promoted: Mapping[str, Sequence[str]],
    evidence: brief_records.WorkEvidence,
    *,
    json_out: bool,
) -> str:
    total = sum(len(ids) for ids in promoted.values())
    if json_out:
        return json.dumps(
            {
                "preview": False,
                "applied": total,
                "divisions": {div: list(ids) for div, ids in sorted(promoted.items())},
                "incomplete": evidence.incomplete,
            },
            sort_keys=True,
        )
    if evidence.incomplete:
        return "Incomplete evidence from " + ", ".join(evidence.incomplete)
    parts = ", ".join(f"{div} {len(ids)}" for div, ids in sorted(promoted.items()))
    suffix = f" ({parts})" if parts else ""
    return f"Promoted {total} routine info briefs to history{suffix}."
