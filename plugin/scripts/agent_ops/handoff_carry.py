"""Carrying a leader's handoff note to its replacement, even past an early archive."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

SESSION_STATE_HEADING = "## Session-local state"
RESTORE_ARCHIVED_SECONDS = 30 * 60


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
    """Return the note a new leader starts from: the live one, else a recent archive.

    A note archived in the last 30 minutes is restored, because the launch that
    archived it may never have reached its leader.
    """
    if live.is_file():
        note = live.read_text("utf-8").strip()
    else:
        hit = recent_archived_note(live, RESTORE_ARCHIVED_SECONDS)
        if hit is None:
            return "none"
        path, age = hit
        note = (
            f"(restored from {path}, archived {int(age // 60)} min ago by a launch "
            f"that may not have reached its leader)\n{path.read_text('utf-8').strip()}"
        )
    if SESSION_STATE_HEADING.lower() in note.lower():
        note += (
            "\nRestart everything listed under Session-local state; "
            "it ended with the previous session."
        )
    return note or "none"
