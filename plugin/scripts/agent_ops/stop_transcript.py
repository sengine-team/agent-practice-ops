"""Find the background tasks a Claude Code transcript still shows as running.

Claude records each background start in a tool result's ``toolUseResult``: a
shell's ``backgroundTaskId``, a Monitor's ``taskId`` and ``timeoutMs``, an async
Agent's ``agentId``, or a SendMessage that resumes an agent. A task ends with a
``<task-notification>`` that carries a ``<status>`` (Monitor events carry none),
with a TaskStop result, or, for a Monitor, when its timeout passes.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from agent_ops.jsontypes import JsonObject, loads_object

_MARKERS = (
    '"backgroundTaskId"',
    '"taskId"',
    '"isAsync"',
    '"resumedAgentId"',
    '"task_id"',
    "<task-notification>",
)
_NOTICE_RE = re.compile(r"<task-notification>(.*?)</task-notification>", re.DOTALL)
_TASK_ID_RE = re.compile(r"<task-id>\s*([^<\s]+)\s*</task-id>")
_STATUS_RE = re.compile(r"<status>\s*[^<\s]+\s*</status>")


def text_field(row: JsonObject | None, key: str) -> str:
    """The string at ``key``, or empty when the row or value is missing."""
    value = row.get(key) if row is not None else None
    return value if isinstance(value, str) else ""


def _stamp(row: JsonObject) -> float | None:
    raw = text_field(row, "timestamp")
    try:
        return datetime.fromisoformat(raw).timestamp() if raw else None
    except ValueError:
        return None


def _started(result: JsonObject, row: JsonObject) -> tuple[str, float | None] | None:
    """The task a tool result started and when a Monitor expires, if any."""
    if shell := text_field(result, "backgroundTaskId"):
        return shell, None
    if result.get("isAsync") is True and (agent := text_field(result, "agentId")):
        return agent, None
    if resumed := text_field(result, "resumedAgentId"):
        return resumed, None
    timeout, monitor = result.get("timeoutMs"), text_field(result, "taskId")
    if not monitor or not isinstance(timeout, (int, float)):
        return None
    begun = _stamp(row)
    if result.get("persistent") is True or begun is None:
        return monitor, None
    return monitor, begun + float(timeout) / 1000


def _notice_text(row: JsonObject) -> str:
    """The text of a queued or delivered notification, never a tool's output."""
    kind = text_field(row, "type")
    if kind == "queue-operation":
        return text_field(row, "content")
    if kind == "attachment":
        attachment = row.get("attachment")
        return text_field(
            attachment if isinstance(attachment, JsonObject) else None, "prompt"
        )
    message = row.get("message")
    if kind == "user" and isinstance(message, JsonObject):
        return text_field(message, "content")
    return ""


def _ended(row: JsonObject) -> set[str]:
    """Task IDs whose final notification or TaskStop result this row carries."""
    done = {
        found.group(1)
        for block in _NOTICE_RE.findall(_notice_text(row))
        if _STATUS_RE.search(block) and (found := _TASK_ID_RE.search(block))
    }
    result = row.get("toolUseResult")
    if isinstance(result, JsonObject) and (stopped := text_field(result, "task_id")):
        done.add(stopped)
    return done


def _apply(row: JsonObject, live: dict[str, float | None]) -> None:
    """Drop the tasks ``row`` ends, then add the task it starts."""
    for task in _ended(row):
        _ = live.pop(task, None)
    result = row.get("toolUseResult")
    is_user = text_field(row, "type") == "user"
    begun = (
        _started(result, row) if is_user and isinstance(result, JsonObject) else None
    )
    if begun is not None:
        live[begun[0]] = begun[1]


def live_tasks(transcript: Path, now: float) -> frozenset[str]:
    """IDs of background tasks the transcript started and has not seen end."""
    live: dict[str, float | None] = {}
    try:
        with transcript.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                row = loads_object(line) if any(m in line for m in _MARKERS) else None
                if row is not None and row.get("isSidechain") is not True:
                    _apply(row, live)
    except OSError:
        return frozenset()
    return frozenset(t for t, ends in live.items() if ends is None or ends > now)


def transcript_reason(transcript: str, now: float) -> str:
    """Name the live background tasks a transcript shows, or empty when none run."""
    if not transcript:
        return ""
    tasks = live_tasks(Path(transcript), now)
    return f"{len(tasks)} background task(s) running in the transcript" if tasks else ""
