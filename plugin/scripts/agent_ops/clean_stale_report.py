"""Word the stale sweep's alerts, and tell a lead once about a failing pane."""

from __future__ import annotations

import logging
import re
import tempfile
import time
from hashlib import sha256
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    type Send = Callable[[str, str, str], bool]

_FAILED = "clean-reap-failed"


class Dispatch(Protocol):
    """What a notice says about the dispatch behind a pane."""

    @property
    def dispatch_id(self) -> str: ...
    @property
    def division(self) -> str: ...


class Attempt(Protocol):
    """A planned close, which may have found the dispatch record."""

    @property
    def rec(self) -> Dispatch | None: ...


def damaged_brief_alerts(paths: Iterable[Path]) -> dict[str, str]:
    """One alert for each damaged brief file, which stops worktree cleanup."""
    return {
        f"briefs-damaged:{path}": (
            f"agent-ops clean cannot read the brief file {path} "
            f"(changed {path.stat().st_mtime_ns}). No worktree is removed on "
            "this machine until it is repaired."
        )
        for path in paths
    }


def _stable(exc: Exception) -> str:
    """The error without temporary names or times, so it reads the same each sweep."""
    reason: object = getattr(exc, "reason", None)
    if reason is not None:
        return str(reason)
    name = type(exc).__name__
    if name == "TimeoutExpired":
        return f"{name}: git did not finish in time"
    text = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
    text = re.sub(re.escape(tempfile.gettempdir()) + r"/[^\s'\"]+", "<temp>", text)
    text = re.sub(r"\b\d{9,}(\.\d+)?\b", "<number>", text)
    return f"{name}: {text}"


def _marker(state_dir: Path, pid: str) -> Path:
    return state_dir / _FAILED / sha256(pid.encode()).hexdigest()[:16]


def pane_recovered(state_dir: Path, pid: str) -> None:
    """Forget the failure sent for ``pid``, so that it is sent again if it returns."""
    _marker(state_dir, pid).unlink(missing_ok=True)


def pane_failed(
    state_dir: Path, pid: str, exc: Exception, plan: Attempt | None, *, send: Send
) -> None:
    """Tell a lead once about a pane that failed, until the error changes."""
    rec = None if plan is None else plan.rec
    dispatch = "unknown" if rec is None else rec.dispatch_id
    division = "" if rec is None else rec.division
    why = _stable(exc)
    said = f"{dispatch}\n{why}".encode(errors="backslashreplace")
    digest = sha256(said).hexdigest()
    body = (
        f"agent-ops clean kept the stale worker pane {pid} for dispatch {dispatch} "
        f"and its tree: {why}."
    )
    try:
        marker = _marker(state_dir, pid)
        if marker.is_file() and marker.read_text(encoding="utf-8") == digest:
            return
        # The queue drops a repeated key; a recurrence needs its own.
        key = f"clean-reap-failed:{pid}:{dispatch}:{digest[:16]}:{time.time_ns()}"
        if send(division, key, body):
            marker.parent.mkdir(parents=True, exist_ok=True)
            _ = marker.write_text(digest, encoding="utf-8")
    except Exception:  # a failed notice must not stop the rest of the sweep
        logging.getLogger(__name__).exception("notice for pane %s failed", pid)
