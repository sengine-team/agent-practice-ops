"""Human-readable summaries for priority preemption records and status views."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.preempt_store import PreemptionRecord


def summary_line(record: PreemptionRecord, *, prefix: str) -> str:
    """Summarize one preemption record on a single line."""
    parts: list[str] = []
    if record.divisions:
        parts.append(f"divisions={','.join(record.divisions)}")
    if record.runs:
        parts.append(
            "runs=" + ",".join(f"{item.run_id}({item.action})" for item in record.runs)
        )
    if record.dispatches:
        parts.append(
            "dispatches=" + ",".join(item.dispatch_id for item in record.dispatches)
        )
    detail = " ".join(parts) or "none"
    return f"{prefix} below {record.below} ({record.id}): {detail}"


def format_status(records: Sequence[PreemptionRecord]) -> list[str]:
    """Render active preemption records for ``agent-ops pause --status``."""
    if not records:
        return ["No active preemptions."]
    lines: list[str] = []
    for rec in records:
        trig = f" trigger={rec.trigger_id}" if rec.trigger_id else ""
        disp = f" dispatch={rec.dispatch_id}" if rec.dispatch_id else ""
        lines.append(f"{summary_line(rec, prefix='Active')}{trig}{disp}")
    return lines
