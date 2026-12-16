"""Read dispatch worktree and branch readiness without changing state."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_target import (
    commit_refusal,
    gate_readiness,
    integration_branch,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

_FINISHED_STATUSES = frozenset({"done", "idle", "exited", "stopped"})


def is_tracked_clean(path: Path, git_run: Runner) -> bool:
    check = git_run(["-C", str(path), "status", "--porcelain", "--untracked-files=no"])
    return check.returncode == 0 and not check.stdout.strip()


def readiness_check(
    rec: DispatchWorktree, statuses: Mapping[str, str], git_run: Runner
) -> IntegrateResult | None:
    if rec.agent in statuses and statuses[rec.agent] not in _FINISHED_STATUSES:
        return rec.result("pending", "agent active")
    wt, repo = Path(rec.worktree), Path(rec.repo)
    if not wt.is_dir() or not repo.is_dir():
        return rec.result("missing", "worktree missing")
    if not is_tracked_clean(wt, git_run):
        return rec.result("deferred", "dirty worktree")
    ahead = git_run(
        ["-C", str(wt), "rev-list", "--max-count=1", f"{rec.base_commit}..HEAD"]
    )
    if ahead.returncode != 0 or not ahead.stdout.strip():
        return rec.result("pending", "no commits ahead")
    return None


def hold_revision(rec: DispatchWorktree, state_dir: Path) -> str | None:
    """Read the candidate commit while the dispatch is still eligible to land."""
    if rec.status != "active":
        return None
    git = make_runner("git")
    if readiness_check(rec, {}, git) is not None or gate_readiness(rec, state_dir):
        return None
    try:
        base = f"refs/heads/{integration_branch(rec.repo, git)}"
    except ValueError:
        return None
    tip = f"refs/heads/{rec.branch}"
    result = git(["-C", rec.repo, "rev-parse", base, tip])
    if result.returncode or commit_refusal(
        rec, result.stdout.splitlines()[-1], state_dir
    ):
        return None
    if git(["-C", rec.repo, "merge-base", "--is-ancestor", tip, base]).returncode != 1:
        return None
    return result.stdout
