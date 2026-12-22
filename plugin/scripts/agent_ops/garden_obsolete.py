"""Messages whose purpose ended, so Garden no longer counts them as unread."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import wake
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree import load_worktrees

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def _nothing_to_commit(worktree: Path, git: Runner) -> bool:
    """True for a checkout with no visible changes.

    A removed worktree needs proof, which ``obsolete_decision_receipts`` checks.
    """
    if not (worktree / ".git").exists():
        return False
    found = git(
        ["-C", str(worktree), "status", "--porcelain", "--untracked-files=normal"]
    )
    return found.returncode == 0 and not found.stdout.strip()


def obsolete_receipts(state_dir: Path) -> set[str]:
    """Cleared decision dialogs, and commit reminders with nothing left to commit.

    A reminder closes only when the dispatch is recorded ``merged`` and its
    worktree is gone or clean.
    """
    git = make_runner("git")
    merged = {
        wake.receipt_id(f"dispatch:{rec.dispatch_id}", "", f"clean:{rec.dispatch_id}")
        for rec in load_worktrees(state_dir)
        if rec.status == "merged" and _nothing_to_commit(Path(rec.worktree), git)
    }
    return wake.obsolete_decision_receipts(state_dir) | merged
