"""Tell a lead about panes and files that stop the stale sweep."""

from __future__ import annotations

import logging
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops import clean_stale_kept, clean_stale_store, cleanup_events

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.clean_sweep import Sweep

    type Notify = Callable[[str, str, str], object]

_DAMAGED = "clean-damaged-briefs.json"


def alert_damaged_briefs(state_dir: Path, notify: Notify) -> None:
    """Alert once for each damaged brief file, which stops worktree cleanup."""
    found = {
        f"briefs-damaged:{path}": (
            f"agent-ops clean cannot read the brief file {path} "
            f"(changed {path.stat().st_mtime_ns}). No worktree is removed on "
            "this machine until it is repaired."
        )
        for path in cleanup_events.damaged_briefs(state_dir)
    }
    clean_stale_store.alert_once(state_dir / _DAMAGED, found, notify)


def pane_failed(sweep: Sweep, pid: str, exc: Exception, notify: Notify) -> None:
    """Record a pane that failed, and tell a lead once for each reason."""
    sweep.acc.errors.append(f"{pid}: could not close or archive: {exc}")
    division: object = getattr(exc, "division", "")
    why: object = getattr(exc, "reason", type(exc).__name__)
    # The queue drops a repeated key, so a standing failure is sent once.
    key = f"clean-reap-failed:{pid}:{sha256(str(why).encode()).hexdigest()[:16]}"
    body = f"agent-ops clean kept the stale worker pane {pid} and its tree: {why}."
    try:
        _ = clean_stale_kept.send(str(division), key, body, notify)
    except Exception:  # a failed notice must not stop the rest of the sweep
        logging.getLogger(__name__).exception("notice for pane %s failed", pid)
