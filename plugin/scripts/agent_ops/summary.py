"""Structured run summary collection: titles, timing, sessions, and blockers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from agent_ops.runs import load_session
from agent_ops.summary_units import UnitProgress, latest_outcomes, unit_signals
from agent_ops.titles import derive_title, run_project, run_repo, run_title

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.declare import Run

__all__ = [
    "MAX_BLOCKER_SNIPPET",
    "MAX_DESC",
    "RunSummary",
    "UnitProgress",
    "age_label",
    "clock_label",
    "collect_summary",
    "concise_text",
    "derive_title",
    "latest_outcomes",
    "run_project",
    "run_repo",
    "run_title",
    "time_remaining",
]

MAX_DESC = 110
MAX_BLOCKER_SNIPPET = 60


@dataclass(frozen=True)
class RunSummary:
    """Structured snapshot of a single run for CLI text and JSON output."""

    run: Run
    status: str
    title: str
    description: str
    project: str
    repo: str
    deadline_local: str
    time_remaining_s: int
    time_remaining: str
    last_progress: str | None
    pause_reasons: tuple[str, ...]
    blockers: tuple[str, ...]
    progress: UnitProgress | None
    worker_models: Mapping[str, str]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.run.id,
            "title": self.title,
            "description": self.description,
            "project": self.project,
            "repo": self.repo,
            "status": self.status,
            "source": self.run.source,
            "worker_kind": self.run.worker_kind,
            "worker_model": self.run.worker_model,
            "worker_models": dict(self.worker_models),
            "deadline": self.run.deadline,
            "deadline_local": self.deadline_local,
            "time_remaining_s": self.time_remaining_s,
            "time_remaining": self.time_remaining,
            "sessions": len(self.run.sessions),
            "agents": self.run.agents,
            "max_agents": self.run.max_agents,
            "last_progress": self.last_progress,
            "pause_reasons": list(self.pause_reasons),
            "blockers": list(self.blockers),
            "progress": self.progress.as_dict() if self.progress is not None else None,
            "report": self.run.report,
        }


def clock_label(stamp: float) -> str:
    """Format an epoch timestamp as ``YYYY-MM-DD HH:MM`` local time."""
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def age_label(seconds: float) -> str:
    """Format a non-negative duration such as ``45s``, ``4m``, or ``2h05m``."""
    whole = max(0, round(seconds))
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m"
    return f"{whole // 3600}h{whole % 3600 // 60:02d}m"


def time_remaining(run: Run, now: float) -> tuple[int, str]:
    """Return ``(remaining_seconds, human_label)`` for ``run`` at ``now``."""
    if run.status == "ended":
        return 0, "ended"
    delta = round(run.deadline - now)
    if delta >= 0:
        return delta, f"{age_label(delta)} left"
    return delta, f"overdue {age_label(-delta)}"


def concise_text(text: str, limit: int = MAX_DESC) -> str:
    """Collapse whitespace and trim ``text`` cleanly at a word boundary."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rfind(" ")
    prefix = cleaned[:cut] if cut >= limit // 2 else cleaned[: limit - 1]
    return f"{prefix.rstrip(' ,;:-—')}…"


def _session_signals(run: Run, now: float) -> tuple[tuple[str, ...], str | None]:
    reasons: list[str] = []
    stamps: list[float] = []
    for session_id in run.sessions:
        session = load_session(session_id)
        if session is None:
            continue
        if session.paused_reason:
            reasons.append(session.paused_reason)
        if session.last_progress is not None:
            stamps.append(session.last_progress)
    last_prog = f"{age_label(now - max(stamps))} ago" if stamps else None
    return tuple(dict.fromkeys(reasons)), last_prog


def collect_summary(run: Run, now: float) -> RunSummary:
    """Gather title, project, progress, blockers, and time remaining for ``run``."""
    pause_reasons, last_prog = _session_signals(run, now)
    progress, unit_blocks, worker_models, status = unit_signals(run, now)
    remaining_s, remaining_label = time_remaining(run, now)
    all_blockers = tuple(
        dict.fromkeys([*(f"paused: {r}" for r in pause_reasons), *unit_blocks])
    )
    if run.units_repo and run.status == "running" and now >= run.deadline:
        all_blockers += ("dispatch: deadline passed",)
    return RunSummary(
        run=run,
        status=status,
        title=run_title(run),
        description=" ".join(run.goal.split()),
        project=run_project(run),
        repo=run_repo(run),
        deadline_local=clock_label(run.deadline),
        time_remaining_s=remaining_s,
        time_remaining=remaining_label,
        last_progress=last_prog,
        pause_reasons=pause_reasons,
        blockers=all_blockers,
        progress=progress,
        worker_models=worker_models,
    )
