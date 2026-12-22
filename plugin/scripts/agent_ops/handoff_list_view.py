"""Context-filtered handoff list filtering and rendering."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    handoff_rollout,
    handoffs,
    handoffs_orders,
    list_format,
    wake,
)
from agent_ops.handoff_identity import canonical_division

if TYPE_CHECKING:
    import argparse


def _is_retired(
    item: handoffs.Handoff, obsolete: set[str], *, explicit_status: str | None
) -> bool:
    if item.done is not None or item.id in obsolete:
        return True
    return explicit_status is None and item.inbox and item.delivered is not None


def _select_handoffs(
    args: argparse.Namespace, moment: float, target_div: str, *, show_all: bool
) -> tuple[list[handoffs.Handoff], int, int]:
    new_only = bool(getattr(args, "new_only", False))
    inbox_only = bool(args.inbox) or new_only
    prio_filter = handoffs.resolve_priority(args)
    all_in_scope = handoffs.list_handoffs(target_div, include_done=True)
    items = handoffs.list_handoffs(
        target_div,
        status=args.status,
        include_done=show_all,
        inbox=inbox_only,
    )
    if inbox_only:
        items = handoffs_orders.pending_inbox(items, moment)
    obsolete = wake.obsolete_decision_receipts(divisions.state_path())
    if not show_all and args.status != "done":
        items = [
            h
            for h in items
            if not _is_retired(h, obsolete, explicit_status=args.status)
        ]
    if prio_filter is not None:
        items = list(
            filter(
                lambda h: handoffs.normalize_priority(h.priority) == prio_filter, items
            )
        )
    omitted_older = 0
    if new_only:
        before = len(items)
        items = wake.filter_new_notices(items, target_div)
        omitted_older = max(0, before - len(items))
    omitted_retired = (
        0
        if any((show_all, args.status, inbox_only, prio_filter))
        else max(0, len(all_in_scope) - len(items))
    )
    items.sort(key=lambda h: (handoffs.priority_rank(h.priority), -h.created))
    return items, omitted_retired, omitted_older


def _handoff_state(item: handoffs.Handoff) -> str:
    parts = [item.division, handoffs.priority_badge(item.priority), item.status]
    parts.append(handoff_rollout.summary(item))
    if item.standing:
        overdue = ", stalled" if handoffs_orders.stalled(item) else ""
        runs = ", ".join(item.runs) if item.runs else "no runs"
        parts.append(f"standing {item.run_length}: {runs}{overdue}")
    return " | ".join(filter(None, parts))


def _handoff_label(status: str | None, *, show_all: bool) -> str:
    if status:
        return f"{status} handoffs"
    return "handoffs" if show_all else "active handoffs"


def _render_handoff_text(
    ordered: list[handoffs.Handoff],
    shown: list[handoffs.Handoff],
    *,
    omitted_notes: list[str],
    status: str | None,
    view: list_format.ListView,
) -> str:
    label = _handoff_label(status, show_all=view.show_all)
    if not ordered:
        footer = list_format.summary_footer(0, 0, label, omitted_notes=omitted_notes)
        return footer or ("No matching handoffs." if status else "No pending handoffs.")
    lines = [
        f"{h.id} [{_handoff_state(h)}] {h.title} — "
        f"{list_format.preview_text(h.message, full=view.full)}"
        for h in shown
    ]
    if footer := list_format.summary_footer(
        len(shown), len(ordered), label, omitted_notes=omitted_notes
    ):
        lines.append(footer)
    return "\n".join(lines)


def batch_inbox_items(
    raw_div: str, moment: float, *, new_only: bool
) -> tuple[str, list[handoffs.Handoff]]:
    """Resolve division and unread inbox items for batch acknowledgement."""
    resolved = raw_div.strip() or list_format.env_division()
    if not resolved:
        return "", []
    target_div = canonical_division(resolved)
    obsolete = wake.obsolete_decision_receipts(divisions.state_path())
    items = [
        h
        for h in handoffs_orders.pending_inbox(
            handoffs.list_handoffs(target_div, inbox=True), moment
        )
        if h.done is None and h.id not in obsolete
    ]
    return target_div, wake.filter_new_notices(items, target_div) if new_only else items


def format_handoff_list(
    args: argparse.Namespace, moment: float
) -> tuple[int, str, str]:
    """Return ``(exit_code, stdout, stderr)`` for ``agent-ops handoff list``."""
    raw_limit: object = getattr(args, "limit", None)
    limit = raw_limit if isinstance(raw_limit, int) else None
    if limit is not None and limit < 0:
        return 2, "", "--limit must be >= 0."
    show_all = bool(args.include_done)
    raw_div = str(args.division or "").strip() or (
        "" if show_all else list_format.env_division()
    )
    target_div = canonical_division(raw_div) if raw_div else ""
    ordered, omitted_retired, omitted_older = _select_handoffs(
        args, moment, target_div, show_all=show_all
    )
    shown, _ = list_format.slice_newest(ordered, limit=limit, show_all=show_all)
    if args.json_out:
        rows = [h.list_entry() for h in shown]
        return 0, json.dumps({"handoffs": rows}, indent=2), ""
    view = list_format.ListView(
        limit=limit, full=bool(getattr(args, "full", False)), show_all=show_all
    )
    notes = [
        *(f"{omitted_retired:,} retired" for _ in (1,) if omitted_retired),
        *(f"{omitted_older:,} older unread" for _ in (1,) if omitted_older),
    ]
    text = _render_handoff_text(
        ordered, shown, omitted_notes=notes, status=args.status, view=view
    )
    return 0, text, ""
