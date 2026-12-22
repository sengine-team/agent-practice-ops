"""Run git with one shared time budget per hook call.

The host kills a hook after 5 s, so the hook sets a budget at the start of
each call (``budget``) and every git subprocess agent-ops starts in that
call shares it: each one gets at most what is left, and none starts once it
is spent. Outside a hook call each git command gets ``GIT_SECONDS``.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

GIT_SECONDS = 3.0
HOOK_SECONDS = 2.5  # every git call in one hook call, together
MIN_SECONDS = 0.05


class _Budget:
    """The deadline of the current hook call, as ``time.monotonic()``."""

    def __init__(self) -> None:
        self.deadline: float | None = None


_BUDGET = _Budget()


@contextmanager
def budget(seconds: float = HOOK_SECONDS) -> Generator[None]:
    """Share ``seconds`` among every git call made inside the block."""
    previous = _BUDGET.deadline
    _BUDGET.deadline = time.monotonic() + seconds
    try:
        yield
    finally:
        _BUDGET.deadline = previous


@dataclass(frozen=True)
class GitResult:
    """What one git command left behind."""

    returncode: int
    stdout: str


def spent() -> bool:
    """Whether the current hook call's git budget is used up."""
    deadline = _BUDGET.deadline
    return deadline is not None and deadline - time.monotonic() < MIN_SECONDS


def run_git_result(
    cwd: str,
    *args: str,
    seconds: float = GIT_SECONDS,
    env: Mapping[str, str] | None = None,
) -> GitResult | None:
    """``git -C cwd args`` with its exit code, for commands such as
    ``merge-tree`` whose non-zero exit is an answer. None when git could not
    run, timed out, or the budget is spent. ``seconds`` caps this one
    command; ``env`` adds to the environment."""
    timeout = seconds
    if _BUDGET.deadline is not None:
        timeout = min(timeout, _BUDGET.deadline - time.monotonic())
        if timeout < MIN_SECONDS:
            return None
    import subprocess

    try:
        done = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=None if env is None else {**os.environ, **env},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return GitResult(done.returncode, done.stdout)


def run_git(cwd: str, *args: str) -> str | None:
    """Raw stdout of ``git -C cwd args``; None on failure, timeout, or a
    spent budget."""
    done = run_git_result(cwd, *args)
    return done.stdout if done is not None and done.returncode == 0 else None
