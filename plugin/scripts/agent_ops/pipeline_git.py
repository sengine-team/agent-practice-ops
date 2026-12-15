"""Git verification and fast-forward landing for ``agent-ops pipeline``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    dispatch_worktree,
    dispatch_worktree_store,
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


@dataclass(frozen=True)
class LandOptions:
    """Target branch and optional remote push settings for fast-forward landing."""

    commit: str
    target_branch: str
    push: bool = False
    remote: str = "origin"
    state_dir: Path | None = None
    pipeline_hold: str = ""


@dataclass(frozen=True)
class LandResult:
    """Outcome of fast-forward merging a reviewed commit into the target branch."""

    ok: bool
    pushed: bool = False
    detail: str = ""


def _git_out(git: Runner, repo: str, *args: str) -> tuple[bool, str, str]:
    res = git(["-C", repo, *args])
    return res.returncode == 0, res.stdout.strip(), res.stderr.strip()


def _worktree_clean(git: Runner, worktree: str) -> bool:
    ok, out, _ = _git_out(
        git, worktree, "status", "--porcelain", "--untracked-files=normal"
    )
    return ok and not out


def _branch_head(git: Runner, repo: str, branch: str) -> str:
    ok, sha, _ = _git_out(
        git, repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"
    )
    return sha if ok else ""


def _resolve_target(repo: str, base_branch: str, git: Runner) -> tuple[str, str]:
    if base_branch.strip():
        target = base_branch.strip()
        ok, _, _ = _git_out(
            git, repo, "rev-parse", "--verify", "-q", f"refs/heads/{target}"
        )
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
    if not _worktree_clean(git_run, rec.worktree):
        return CommitCheck(
            False, detail=f"Build worktree {rec.worktree} has uncommitted changes."
        )
    ok_head, commit, _ = _git_out(
        git_run, rec.worktree, "rev-parse", "--verify", "-q", "HEAD"
    )
    branch_sha = _branch_head(git_run, rec.repo, rec.branch)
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


def _check_primary_checkout(repo: str, target: str, git: Runner) -> str:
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


def _ff_merge(repo: str, target: str, commit: str, git: Runner) -> str:
    target_ref = f"refs/heads/{target}"
    already = git(["-C", repo, "merge-base", "--is-ancestor", commit, target_ref])
    if already.returncode == 0:
        return ""
    can_ff = git(["-C", repo, "merge-base", "--is-ancestor", target_ref, commit])
    if can_ff.returncode != 0:
        return (
            f"Cannot fast-forward `{target}` to {commit[:12]}; "
            "integration branch has diverged."
        )
    merged = git(["-C", repo, "merge", "--ff-only", commit])
    if merged.returncode != 0:
        detail = merged.stderr.strip() or merged.stdout.strip() or "git merge failed"
        return f"Fast-forward merge of {commit[:12]} into `{target}` failed: {detail}"
    return ""


def _finalize_worktree(
    rec: DispatchWorktree, git: Runner, state_dir: Path | None, pipeline_hold: str = ""
) -> None:
    dispatch_worktree_store.finish_records(rec.dispatch_id, "merged", state_dir)
    if pipeline_hold:
        dispatch_worktree.pipeline_hold(
            rec.dispatch_id, pipeline_hold, state_dir, release=True
        )
    removed = git(["-C", rec.repo, "worktree", "remove", rec.worktree])
    if removed.returncode == 0:
        _ = git(["-C", rec.repo, "branch", "-d", rec.branch])
    for brief in briefs.list_briefs(rec.division, state_dir=state_dir):
        if (
            brief.run_id == rec.dispatch_id
            and dispatch_worktree_store.is_integration_blocker(brief)
        ):
            _ = briefs.resolve_brief(brief.id, state_dir=state_dir)


def fast_forward_land(
    rec: DispatchWorktree,
    opts: LandOptions,
    git: Runner | None = None,
) -> LandResult:
    """Fast-forward merge ``opts.commit`` into ``opts.target_branch`` and optionally push."""
    git_run = make_runner("git") if git is None else git
    detail = ""
    with dispatch_worktree.dispatch_lock(Path(rec.repo), opts.state_dir):
        if not _worktree_clean(git_run, rec.worktree):
            detail = f"Build worktree {rec.worktree} became dirty before landing."
        elif _branch_head(git_run, rec.repo, rec.branch) != opts.commit:
            detail = (
                f"Branch `{rec.branch}` moved from reviewed commit {opts.commit[:12]}."
            )
        elif checkout := _check_primary_checkout(rec.repo, opts.target_branch, git_run):
            detail = checkout
        elif held := dispatch_worktree.pipeline_hold_refusal(
            rec, opts.target_branch, git_run, opts.state_dir, opts.pipeline_hold
        ):
            detail = held.describe()
        elif not (
            detail := _ff_merge(rec.repo, opts.target_branch, opts.commit, git_run)
        ):
            _finalize_worktree(rec, git_run, opts.state_dir, opts.pipeline_hold)
    pushed = False
    if not detail and opts.push:
        result = git_run(["-C", rec.repo, "push", opts.remote, opts.target_branch])
        pushed = result.returncode == 0
        if not pushed:
            why = result.stderr.strip() or result.stdout.strip() or "git push failed"
            detail = f"Merged {opts.commit[:12]} into `{opts.target_branch}`, but push failed: {why}"
    return LandResult(not detail, pushed=pushed, detail=detail)
