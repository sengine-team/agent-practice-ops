"""Tie a claim to be in a Herdr pane to this process's own ancestors."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.codex_hook_screen import process_info

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_ops.commands import Runner


def _ancestors() -> Iterator[int]:
    pid = os.getppid()
    while pid > 1:
        yield pid
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        pid = int(stat.rpartition(")")[2].split()[1])


def in_pane(herdr: Runner, pane: str) -> bool:
    """Whether this process descends from the shell Herdr records for ``pane``."""
    info = process_info(herdr, pane)
    shell = info.get("shell_pid")
    if info.get("pane_id") != pane or not isinstance(shell, int):
        return False
    try:
        return shell in _ancestors()
    except (OSError, ValueError, IndexError):
        return False
