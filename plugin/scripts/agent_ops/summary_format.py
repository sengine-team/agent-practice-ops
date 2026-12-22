"""Text and JSON formatting for human-readable run summaries."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops.declare import describe
from agent_ops.summary import (
    MAX_BLOCKER_SNIPPET,
    collect_summary,
    concise_text,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.declare import Run


def format_list_line(run: Run, now: float) -> str:
    """One human-first summary line for ``agent-ops list``."""
    info = collect_summary(run, now)
    head = f"[{info.project}] {info.title}" if info.project else info.title
    status_part = (
        info.status
        if info.run.source == "declared"
        else f"{info.status} [{info.run.source}]"
    )
    timing = info.deadline_local if info.run.status == "ended" else info.time_remaining
    parts = [f"{head} ({info.run.id})", status_part, timing]
    if info.progress is not None:
        parts.append(info.progress.short_label())
    if info.run.status != "ended" and info.blockers:
        first = concise_text(info.blockers[0], MAX_BLOCKER_SNIPPET)
        parts.append(f"blockers: {len(info.blockers)} ({first})")
    desc = concise_text(info.description)
    if desc and desc.lower() != info.title.lower():
        parts.append(f"— {desc}")
    return "  ".join(parts)


def format_status_header(
    run: Run, now: float, *, include_blockers: bool = True
) -> list[str]:
    """Top status lines for ``agent-ops status`` (both plain and unit runs)."""
    info = collect_summary(run, now)
    status = info.status
    if status == info.run.status and status != "ended":
        status = f"{status} ({info.time_remaining})"
    if info.pause_reasons:
        status = f"{status}; {'; '.join(info.pause_reasons)}"
    lines = [describe(replace(info.run, title=info.title))]
    if info.project:
        lines.append(f"Project: {info.project} ({info.repo})")
    lines.append(f"Status: {status}")
    lines.append(
        f"Source: {info.run.source}. Sessions: {len(info.run.sessions)}. "
        f"Agents: {info.run.agents} of {info.run.max_agents}."
    )
    if run.worker_kind:
        model = f" ({run.worker_model})" if run.worker_model else ""
        lines.append(f"Worker host: {run.worker_kind}{model}.")
    if info.worker_models:
        models = ", ".join(
            f"{unit} ({model})" for unit, model in info.worker_models.items()
        )
        lines.append(f"Latest worker models: {models}.")
    if include_blockers:
        blocker_text = "; ".join(info.blockers) if info.blockers else "none."
        lines.append(f"Blockers: {blocker_text}")
    lines.append(f"Report: {info.run.report}")
    return lines


def format_blockers_line(run: Run, now: float) -> str:
    """One ``Blockers: ...`` line for a run with units."""
    info = collect_summary(run, now)
    return f"Blockers: {'; '.join(info.blockers) if info.blockers else 'none.'}"


def format_json(runs: Sequence[Run], now: float, *, single: bool = False) -> str:
    """Structured JSON view of one run or a list of runs."""
    if single:
        return json.dumps(collect_summary(runs[0], now).as_dict(), indent=2)
    payload = {"runs": [collect_summary(run, now).as_dict() for run in runs]}
    return json.dumps(payload, indent=2)
