"""Carrying a leader's handoff note to its replacement, even past an early archive."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

SESSION_STATE_HEADING = "## Session-local state"
RESTORE_ARCHIVED_SECONDS = 30 * 60
MAX_CARRIED_CHARS = 3500
_MAX_SESSION_CHARS = 1500
_RESTART_REMINDER = (
    "\nRestart everything listed under Session-local state; "
    "it ended with the previous session."
)


def _split_session_state(note: str) -> tuple[str, str]:
    lower = note.lower()
    idx = lower.find(SESSION_STATE_HEADING.lower())
    if idx == -1:
        return note, ""
    head = note[:idx].rstrip()
    tail = note[idx:].strip()
    next_heading = tail.find("\n## ", len(SESSION_STATE_HEADING))
    if next_heading != -1:
        after = tail[next_heading:].strip()
        tail = tail[:next_heading].strip()
        head = f"{head}\n\n{after}".strip()
    return head, tail


def _trim_lines(text: str, budget: int) -> str:
    if len(text) <= budget:
        return text
    if budget <= 0:
        return ""
    clipped = text[:budget]
    if "\n" in clipped:
        clipped = clipped.rsplit("\n", 1)[0]
    return clipped.rstrip()


def _cap_note(note: str, source: Path) -> str:
    has_session = SESSION_STATE_HEADING.lower() in note.lower()
    suffix = _RESTART_REMINDER if has_session else ""
    budget = MAX_CARRIED_CHARS - len(suffix)
    if len(note) <= budget:
        return f"{note}{suffix}"
    head, session_block = _split_session_state(note)
    kept_session = (
        _trim_lines(session_block, _MAX_SESSION_CHARS) if session_block else ""
    )
    marker_budget = 140
    head_budget = max(200, budget - len(kept_session) - marker_budget)
    kept_head = _trim_lines(head, head_budget)
    omitted = max(0, len(note) - len(kept_head) - len(kept_session))
    marker = (
        f"... (truncated {omitted:,} chars from {source}; "
        "read the full handoff file only if needed)"
    )
    parts = [part for part in (kept_head, marker, kept_session) if part]
    return "\n\n".join(parts) + suffix


def recent_archived_note(
    live: Path, max_age_s: float, *, now: float | None = None
) -> tuple[Path, float] | None:
    """Return ``(path, age_s)`` of the newest archive of ``live`` within ``max_age_s``."""
    stamped: list[tuple[int, Path]] = []
    for path in (live.parent / "archive").glob(f"{live.stem}-*{live.suffix}"):
        tail = path.stem.rsplit("-", 1)[-1]
        if tail.isdigit():
            stamped.append((int(tail), path))
    if not stamped:
        return None
    archived_at, path = max(stamped)
    age = (time.time() if now is None else now) - archived_at
    return (path, max(0.0, age)) if age <= max_age_s else None


def prior_handoff_note(live: Path) -> str:
    """Return a bounded leader handoff note (< 4 KB), restoring a recent archive if needed."""
    source = live
    if live.is_file():
        note = live.read_text("utf-8").strip()
    else:
        hit = recent_archived_note(live, RESTORE_ARCHIVED_SECONDS)
        if hit is None:
            return "none"
        source, age = hit
        note = (
            f"(restored from {source}, archived {int(age // 60)} min ago by a launch "
            f"that may not have reached its leader)\n{source.read_text('utf-8').strip()}"
        )
    if not note:
        return "none"
    return _cap_note(note, source)
