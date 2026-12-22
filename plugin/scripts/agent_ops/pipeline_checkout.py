"""Pipeline checkout."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_worktree_target,
)
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from agent_ops.dispatch_worktree_store import DispatchWorktree


@dataclass(frozen=True)
class CommitCheck:
    """Result of verifying a clean committed build worktree."""

    ok: bool
    commit: str = ""
    target_branch: str = ""
    detail: str = ""


def _git_out(git: Runner, repo: str, *args: str) -> tuple[bool, str, str]:
    res = git(["-C", repo, *args])
    return res.returncode == 0, res.stdout.strip(), res.stderr.strip()


def worktree_clean(git: Runner, worktree: str) -> bool:
    ok, out, _ = _git_out(
        git, worktree, "status", "--porcelain", "--untracked-files=normal"
    )
    return ok and not out


def branch_head(git: Runner, repo: str, branch: str) -> str:
    ref = f"refs/heads/{branch}"
    ok, sha, _ = _git_out(git, repo, "rev-parse", "--verify", "-q", ref)
    return sha if ok else ""


def _resolve_target(repo: str, base_branch: str, git: Runner) -> tuple[str, str]:
    if target := base_branch.strip():
        ref = f"refs/heads/{target}"
        ok, _, _ = _git_out(git, repo, "rev-parse", "--verify", "-q", ref)
        if not ok:
            return "", f"Target branch `{target}` does not exist in {repo}."
        return target, ""
    try:
        return dispatch_worktree_target.integration_branch(repo, git), ""
    except ValueError as err:
        return "", str(err)


def verify_clean_commit(
    rec: DispatchWorktree,
    git: Runner | None = None,
    *,
    base_branch: str = "",
) -> CommitCheck:
    """Verify the build worktree is clean, matches its branch, and is ahead of base."""
    git_run = make_runner("git") if git is None else git
    if not Path(rec.worktree).is_dir() or not Path(rec.repo).is_dir():
        return CommitCheck(
            False, detail=f"Build worktree or repo missing: {rec.worktree}"
        )
    if not worktree_clean(git_run, rec.worktree):
        return CommitCheck(
            False, detail=f"Build worktree {rec.worktree} has uncommitted changes."
        )
    ok_head, commit, _ = _git_out(
        git_run, rec.worktree, "rev-parse", "--verify", "-q", "HEAD"
    )
    branch_sha = branch_head(git_run, rec.repo, rec.branch)
    if not ok_head or not commit or branch_sha != commit:
        return CommitCheck(
            False,
            detail=f"Branch `{rec.branch}` does not match worktree HEAD in {rec.worktree}.",
        )
    ok_ahead, ahead, _ = _git_out(
        git_run, rec.worktree, "rev-list", "--max-count=1", f"{rec.base_commit}..HEAD"
    )
    if not ok_ahead or not ahead:
        return CommitCheck(
            False,
            detail=f"Build dispatch {rec.dispatch_id} has no commits ahead of {rec.base_commit[:12]}.",
        )
    target, err = _resolve_target(rec.repo, base_branch, git_run)
    if err:
        return CommitCheck(False, detail=err)
    return CommitCheck(True, commit=commit, target_branch=target)


def check_primary_checkout(repo: str, target: str, git: Runner) -> str:
    ok_ref, ref, _ = _git_out(git, repo, "symbolic-ref", "-q", "HEAD")
    if not ok_ref or ref != f"refs/heads/{target}":
        current = ref.removeprefix("refs/heads/") if ref else "detached"
        return (
            f"Primary checkout {repo} is on `{current}`, not `{target}`. "
            f"Check out `{target}` before landing."
        )
    ok_clean, status, _ = _git_out(
        git, repo, "status", "--porcelain", "--untracked-files=no"
    )
    if not ok_clean or status:
        return f"Primary checkout {repo} has uncommitted tracked changes."
    return ""
