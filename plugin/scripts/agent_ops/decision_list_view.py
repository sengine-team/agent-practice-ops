"""Context-filtered decision list parser and formatter."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import decision_dashboard as decision_dashboard
from agent_ops import divisions, list_format

if TYPE_CHECKING:
    import argparse

    from agent_ops.jsontypes import JsonObject


def configure_list_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops decisions list`` filter and pagination flags."""
    _ = cmd.add_argument("--division", default="", help="filter to one division")
    list_format.add_bounded_list_args(cmd, include_all=True)
    _ = cmd.add_argument("--json", dest="json_out", action="store_true")


def _str_field(row: JsonObject, key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) else ""


def _decision_stamp(row: JsonObject) -> float:
    stamps = [
        float(val)
        for key in ("answered", "cleared", "reappeared", "seen", "created")
        if isinstance((val := row.get(key)), (int, float)) and not isinstance(val, bool)
    ]
    return max(stamps) if stamps else 0.0


def _decision_status(row: JsonObject) -> str:
    if row.get("answer") is not None:
        return "answered"
    if row.get("tabled") is not None:
        return "deferred"
    if row.get("local_disposition") is not None:
        return "local"
    if row.get("cleared") is not None:
        return "cleared"
    return "active" if row.get("active") is True else "open"


def _decision_line(row: JsonObject, *, full: bool) -> str:
    did = _str_field(row, "id") or "?"
    div = _str_field(row, "division") or "general"
    kind = _str_field(row, "kind") or "unknown"
    subject = (
        _str_field(row, "title")
        or _str_field(row, "pane")
        or _str_field(row, "agent")
        or kind
    )
    detail = (
        _str_field(row, "summary")
        or _str_field(row, "answer")
        or _str_field(row, "question")
        or _str_field(row, "source")
    )
    prefix = f"{did} [{div} | {kind} | {_decision_status(row)}] {subject}"
    prefix += list_format.approval_note(row)
    if not detail:
        return prefix
    return f"{prefix} — {list_format.preview_text(detail, full=full)}"


def _is_unresolved(row: JsonObject) -> bool:
    settled = ("cleared", "local_disposition", "answer", "tabled")
    return all(row.get(key) is None for key in settled)


def _scope_and_order(
    rows: list[JsonObject], *, division: str, show_all: bool
) -> tuple[list[JsonObject], int, str | None]:
    raw = division.strip() or ("" if show_all else list_format.env_division())
    target: str | None = None
    if raw:
        matched = divisions.find_division(raw, divisions.load_divisions())
        target = matched.name if matched is not None else raw
    scoped = (
        [row for row in rows if _str_field(row, "division") == target]
        if target is not None
        else rows
    )
    omitted_resolved = 0
    if not show_all:
        open_rows = [row for row in scoped if _is_unresolved(row)]
        omitted_resolved = len(scoped) - len(open_rows)
        scoped = open_rows
    ordered = [
        row
        for _, row in sorted(
            enumerate(scoped),
            key=lambda pair: (_decision_stamp(pair[1]), pair[0]),
            reverse=True,
        )
    ]
    return ordered, omitted_resolved, target


def render_decisions_list(rows: list[JsonObject], args: argparse.Namespace) -> str:
    """Filter, order newest-first, slice, and format recorded decisions."""
    raw_limit: object = getattr(args, "limit", None)
    view = list_format.ListView(
        limit=raw_limit if isinstance(raw_limit, int) else None,
        full=bool(getattr(args, "full", False)),
        show_all=bool(getattr(args, "show_all", False)),
        json_out=bool(getattr(args, "json_out", False)),
    )
    ordered, omitted_resolved, target = _scope_and_order(
        rows, division=str(getattr(args, "division", "") or ""), show_all=view.show_all
    )
    shown, total = list_format.slice_newest(
        ordered, limit=view.limit, show_all=view.show_all
    )
    if view.json_out:
        return json.dumps(shown, indent=2)
    notes = [f"{omitted_resolved:,} resolved"] if omitted_resolved else []
    label = "decisions" if view.show_all else "open decisions"
    if not ordered:
        footer = list_format.summary_footer(0, 0, label, omitted_notes=notes)
        return footer or ("No matching decisions." if target else "No open decisions.")
    lines = [_decision_line(row, full=view.full) for row in shown]
    if footer := list_format.summary_footer(
        len(shown), total, label, omitted_notes=notes
    ):
        lines.append(footer)
    return "\n".join(lines)
