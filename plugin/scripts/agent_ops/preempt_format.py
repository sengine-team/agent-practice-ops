"""Human-readable summaries for priority preemption commands and policy notes."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.preempt import PreemptResult, ResumeResult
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


def format_preempt(result: PreemptResult) -> list[str]:
    """Render human-readable output for one preemption pass."""
    if result.record is None:
        return list(result.notes) or ["No active lower-priority work streams to pause."]
    prefix = "Would preempt" if result.dry_run else "Preempted"
    if result.reused:
        prefix = "Already preempted"
    lines = [summary_line(result.record, prefix=prefix)]
    if not result.dry_run:
        lines.append("Resume afterward with: agent-ops resume --preempted")
    lines.extend(result.notes)
    return lines


def format_resume(result: ResumeResult) -> list[str]:
    """Render human-readable output for lifting preemptions."""
    if not result.resumed_ids:
        return ["No active preemptions to resume."]
    parts: list[str] = []
    if result.divisions:
        parts.append(f"divisions={','.join(result.divisions)}")
    if result.runs:
        parts.append(f"runs={','.join(result.runs)}")
    if result.dispatches:
        parts.append(f"dispatches={','.join(result.dispatches)}")
    detail = " ".join(parts) or "none"
    return [
        f"Resumed preemption {', '.join(result.resumed_ids)}: {detail}",
        *result.notes,
    ]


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
