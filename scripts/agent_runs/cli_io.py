"""Where the ``agent-runs`` commands write their lines."""

from __future__ import annotations

import sys


def out(line: str) -> None:
    """Write one line to standard output."""
    _ = sys.stdout.write(f"{line}\n")


def err(line: str) -> None:
    """Write one line to standard error, marked with the program name."""
    _ = sys.stderr.write(f"agent-runs: {line}\n")
