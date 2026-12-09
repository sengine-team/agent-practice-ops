"""Run an outside program from a list of arguments, as a value that tests can fake.

``spawn`` and the integrator call ``git`` and ``herdr`` through a
``Runner``: a function that takes the argument list (without the program's
name) and returns what the program did. ``make_runner`` builds the real one.
Nothing here ever builds a shell string.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

NOT_FOUND = 127
TIMED_OUT = 124
COMMAND_SECONDS = 120.0  # `herdr agent start` waits up to 30 s for the agent


@dataclass(frozen=True)
class CommandResult:
    """What a finished program left behind."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


type Runner = Callable[[Sequence[str]], CommandResult]


def make_runner(program: str, *, seconds: float = COMMAND_SECONDS) -> Runner:
    """A ``Runner`` for ``program``, found on ``PATH`` at each call."""

    def run(args: Sequence[str]) -> CommandResult:
        try:
            done = subprocess.run(
                [program, *args],
                capture_output=True,
                text=True,
                timeout=seconds,
                check=False,
            )
        except FileNotFoundError:
            return CommandResult(NOT_FOUND, "", f"{program}: not found on PATH")
        except subprocess.TimeoutExpired:
            return CommandResult(TIMED_OUT, "", f"{program}: no answer in {seconds}s")
        except OSError as exc:
            return CommandResult(NOT_FOUND, "", f"{program}: {exc}")
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return run
