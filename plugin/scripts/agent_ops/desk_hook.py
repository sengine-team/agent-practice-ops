"""Let work producers start a sleeping division desk without importing its launcher.

Handoffs, messages and briefs call ``wake`` before they queue work for a division.
The CLI registers the real waker; with nothing registered, ``wake`` does nothing,
so library callers and tests never reach Herdr by accident.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

type Waker = Callable[[str, str], str]

_waker: list[Waker] = []


def register(waker: Waker) -> None:
    """Install the function that starts a sleeping desk for a division or agent name."""
    _waker[:] = [waker]


def clear() -> None:
    """Remove the registered waker."""
    _waker.clear()


def wake(target: str, reason: str) -> str:
    """Start ``target``'s desk if it sleeps; return the outcome, or "" when unregistered."""
    return _waker[0](target, reason) if _waker and target.strip() else ""
