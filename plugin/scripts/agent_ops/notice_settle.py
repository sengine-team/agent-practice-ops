"""Decide when a dispatch notice needs nothing more from its division lead."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_sessions, paths

if TYPE_CHECKING:
    from agent_ops.brief_codec import Brief

READ_ONLY_MODES = frozenset({"investigate", "review"})


def dispatch_mode(dispatch_id: str, state_dir: Path | None = None) -> str:
    """The recorded launch mode of ``dispatch_id``, or empty when unknown."""
    if not dispatch_id or Path(dispatch_id).name != dispatch_id:
        return ""
    root = paths.state_dir() if state_dir is None else state_dir
    try:
        launch = clean_sessions.read_obj(root / "dispatches" / f"{dispatch_id}.json")
    except (UnicodeError, ValueError):
        return ""
    mode = launch.get("mode") if launch is not None else None
    if launch is None or launch.get("dispatch_id") != dispatch_id:
        return ""
    return mode if isinstance(mode, str) else ""


def quiet_read_only(
    dispatch_id: str, brief: Brief | None, state_dir: Path | None = None
) -> bool:
    """True for a finished investigate or review dispatch whose info brief is history."""
    if brief is None or brief.severity != "info" or brief.work != "history":
        return False
    if brief.has_hold:
        return False
    return dispatch_mode(dispatch_id, state_dir) in READ_ONLY_MODES
