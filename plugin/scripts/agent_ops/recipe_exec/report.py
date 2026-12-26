"""File a gate brief or queue one build dispatch for a finished recipe."""

from __future__ import annotations

import time
from pathlib import Path
from shlex import join
from typing import TYPE_CHECKING

from agent_ops.briefs import BriefInput, add_brief
from agent_ops.dispatch_queue_store import QueuedDispatch, enqueue, entries
from agent_ops.divisions import make_id

if TYPE_CHECKING:
    from agent_ops.recipe_exec.records import Record
    from agent_ops.recipe_runner.core import Escalation, GateBrief

_TAIL_LINES = 40
_TAIL_CHARS = 4000


def log_tail(path: str) -> str:
    """Return the last lines of a recipe log, shortened so a dispatch stays small."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(log unreadable: {exc})"
    tail = "\n".join(text.splitlines()[-_TAIL_LINES:])
    if len(tail) <= _TAIL_CHARS:
        return tail
    return tail[-_TAIL_CHARS:]


def escalation_task(record: Record, escalation: Escalation) -> str:
    """Describe the failure, the pinned command, and the log a worker should read."""
    lines = (
        f"Recipe {record.id} needs a worker.",
        f"Reason: {escalation.reason}.",
        f"Repo: {record.repo}",
        f"Expected SHA: {record.expected_sha}",
        f"Command: {join(record.argv)}",
        escalation.summary,
        f"Log: {escalation.log_path}",
        "Log tail:",
        log_tail(escalation.log_path),
    )
    return "\n".join(lines)


class LiveReporter:
    """Write the gate brief, or enqueue one build dispatch named for this recipe."""

    def gate(self, record: Record, brief: GateBrief) -> str:
        filed = add_brief(
            BriefInput(
                division=record.division,
                title=brief.title,
                summary=brief.summary,
                severity="info",
                repo=record.repo,
                run_id=record.id,
                notify=False,
                work="history",
            )
        )
        return filed.id

    def escalate(self, record: Record, escalation: Escalation) -> str:
        name = f"recipe-{record.id}"
        found = _existing(name)
        if found is not None:
            return found
        moment = time.time()
        entry = QueuedDispatch(
            id=make_id("q", moment),
            queued_at=moment,
            repo=record.repo,
            task=escalation_task(record, escalation),
            mode="build",
            division=record.division,
            name=name,
        )
        _ = enqueue(entry)
        return entry.id


def _existing(name: str) -> str | None:
    for entry in entries():
        if entry.name == name:
            return entry.id
    return None
