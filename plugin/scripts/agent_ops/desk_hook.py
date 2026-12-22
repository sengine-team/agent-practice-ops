"""Let work producers start a sleeping division desk without importing its launcher.

Handoffs, messages and briefs call ``wake`` before they queue work for a division.
The CLI registers the real waker; with nothing registered, ``wake`` does nothing,
so library callers and tests never reach Herdr by accident.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

type Waker = Callable[[str, str], str]

_resuming: ContextVar[str] = ContextVar("resuming", default="")
_waker: list[Waker] = []
_pause: list[Waker] = []
_resume: list[Waker] = []


def register(waker: Waker) -> None:
    """Install the function that starts a sleeping desk for a division or agent name."""
    _waker[:] = [waker]


def register_pause(notice: Waker) -> None:
    """Install the function that tells a busy division lead its division paused."""
    _pause[:] = [notice]


def register_resume(notice: Waker) -> None:
    """Install the function that tells a division lead its division is active again."""
    _resume[:] = [notice]


def clear() -> None:
    """Remove the registered waker, pause notice and resume notice."""
    _waker.clear()
    _pause.clear()
    _resume.clear()


def wake(target: str, reason: str) -> str:
    """Start ``target``'s desk if it sleeps; return the outcome, or "" when unregistered."""
    if target == _resuming.get():
        return ""
    return _waker[0](target, reason) if _waker and target.strip() else ""


def pause_notice(target: str, body: str) -> str:
    """Tell ``target``'s lead it paused; return the outcome, or "" when unregistered."""
    return _pause[0](target, body) if _pause and target.strip() else ""


def resume_notice(target: str, body: str) -> str:
    """Tell ``target``'s lead it is active again; return the outcome, or "" when unregistered."""
    if not _resume or not target.strip():
        return ""
    # settle() wakes this desk after the queue and hold updates finish.
    token = _resuming.set(target)
    try:
        return _resume[0](target, body)
    finally:
        _resuming.reset(token)


def settle(
    held: Iterable[str], resumed: Iterable[str], notice: str, resumed_notice: str = ""
) -> list[str]:
    """Settle notices before waking resumed desks; return a line per failure."""
    jobs: list[tuple[str, str, Waker, str]] = [
        (n, "pause notice", pause_notice, notice) for n in sorted(held)
    ]
    for n in sorted(resumed):
        if resumed_notice:
            jobs.append((n, "resume notice", resume_notice, resumed_notice))
        jobs.append((n, "desk wake", wake, "division resumed"))
    found = ((name, what, call(name, arg)) for name, what, call, arg in jobs)
    return [f"  {n} {w} {out}" for n, w, out in found if out.startswith("failed:")]
