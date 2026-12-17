"""Render Garden usage evidence for the digest."""

from __future__ import annotations

from dataclasses import asdict
from html import escape
from typing import TYPE_CHECKING

from agent_ops.garden_usage_signals import coverage, measured_shares, window_date

if TYPE_CHECKING:
    from agent_ops.garden_usage_signals import Report, Session


def _session_lines(session: Session) -> list[str]:
    lines = [
        f"- Claude {escape(session.key)}/{row.agent_id or row.call_id or '?'} "
        f"{row.role or '?'} {row.status}. Requested {row.requested or '?'}, "
        f"parent {row.parent or '?'}, resolved {row.resolved or '?'}, "
        f"observed {', '.join(row.observed_models) or '?'}, "
        f"provenance {row.provenance or '?'}.{' Partial trace.' if row.partial else ''}"
        for row in session.children
    ]
    if session.partial:
        lines.insert(
            0,
            f"- {escape(session.host)} session {escape(session.key)} has partial or unavailable evidence.",
        )
    return lines


def _prompt_lines(report: Report) -> list[str]:
    lines: list[str] = []
    for file in _inventory(report):
        size = "unknown size" if file["size"] is None else f"{file['size']} bytes"
        scope = escape(str(file["scope"] or "global"))
        lines.append(
            f"- {escape(str(file['path']))} ({scope}), {size}, loaded {file['loaded']}."
        )
    loads = [row for session in report.sessions for row in session.loads]
    if not loads:
        lines.append("- Prompt load estimate unavailable.")
    for load in loads:
        tokens = load.tokens
        value = (
            "estimate unavailable"
            if tokens is None
            else f"estimated {tokens:g} tokens (UTF-8 bytes / 4)"
        )
        lines.append(
            f"- {escape(load.path)} {load.component or 'unknown component'}, {value}."
        )
    return lines


def append_markdown(markdown: str, report: Report) -> str:
    result = report_to_dict(report)
    start = window_date(report.window.cutoff)
    end = window_date(report.window.now)
    lines = ["## Garden usage evidence", "", f"Window {start} through {end}.", ""]
    lines.extend(
        f"- {key.replace('_', ' ')} {result[key]}"
        for key in (
            "sessions",
            "child_coverage",
            "request_coverage",
            "inventory_coverage",
            "load_coverage",
        )
    )
    if report.inventory_partial:
        lines.append("- Prompt inventory is partial.")
    for session in report.sessions:
        lines.extend(_session_lines(session))
    shares = measured_shares(report.sessions)
    if shares:
        lines.extend(
            f"- {row['host']} {row['component']} measured {row['tokens']}/{row['input_tokens']} "
            f"input tokens ({row['basis']}, {row['cache']}). Coverage {row['coverage']}."
            for row in shares
        )
    else:
        lines.append("- Measured component token share is unavailable.")
    lines.extend(_prompt_lines(report))
    return markdown.rstrip() + "\n\n" + "\n".join(lines) + "\n"


def report_to_dict(report: Report) -> dict[str, object]:
    children = [(s, c) for s in report.sessions for c in s.children]
    requests = [r for s in report.sessions for r in s.requests]
    loads = [row for s in report.sessions for row in s.loads]
    return {
        "window": asdict(report.window),
        "sessions": coverage(
            len(report.sessions), sum(not s.partial for s in report.sessions)
        ),
        "session_details": [
            {
                "session": s.key,
                "host": s.host,
                "scope": s.division,
                "partial": s.partial,
            }
            for s in report.sessions
        ],
        "child_coverage": coverage(
            len(children),
            sum(c.status in ("candidate", "verified", "override") for _, c in children),
        ),
        "children": [
            dict(session=s.key, scope=s.division, **asdict(c)) for s, c in children
        ],
        "request_coverage": coverage(
            len(requests), sum(r is not None for r in requests)
        ),
        "shares": measured_shares(report.sessions),
        "files": _inventory(report),
        "inventory_coverage": coverage(
            len(report.files), sum(f.size is not None for f in report.files)
        ),
        "inventory_partial": report.inventory_partial,
        "load_coverage": coverage(
            len(loads), sum(row.tokens is not None for row in loads)
        ),
        "load_estimates": [
            dict(**asdict(row), formula="UTF-8 bytes / 4", tokens=row.tokens)
            for row in loads
        ],
        "policy_findings": report.findings(),
    }


def _inventory(report: Report) -> list[dict[str, object]]:
    loaded = {(s.division, path) for s in report.sessions for path in s.loaded_paths()}
    global_loaded = {path for _, path in loaded}
    return [
        dict(
            **asdict(file),
            loaded="observed"
            if (
                (file.scope, file.path) in loaded
                if file.scope
                else file.path in global_loaded
            )
            else "unknown",
        )
        for file in report.files
    ]
