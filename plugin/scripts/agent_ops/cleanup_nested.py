"""Spot work that removing a worktree would destroy without any trace in its branch."""

from __future__ import annotations

import os
from pathlib import Path


def _unreadable(error: OSError) -> None:
    raise error


def holds_nested_repo(tree: Path) -> bool:
    """True when a folder below ``tree`` has its own ``.git``, or cannot be read.

    Git archives such a folder as a bare commit pointer, and removal deletes its
    files and history. This covers nested clones, ignored or not, and submodules.
    """
    try:
        for root, dirs, files in os.walk(tree, onerror=_unreadable):
            if Path(root) != tree and (".git" in dirs or ".git" in files):
                return True
    except OSError:
        return True
    return False
