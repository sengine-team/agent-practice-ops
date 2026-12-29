"""Git verification and fast-forward landing for ``agent-ops pipeline``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    dispatch_worktree,
    dispatch_worktree_finish,
    dispatch_worktree_store,
    dispatch_worktree_target,
    hook_change,
    local_publication,
    verification_batch,
    verification_batch_checks,
)
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from agent_ops.dispatch_worktree_store import DispatchWorktree


from agent_ops.pipeline_checkout import CommitCheck as CommitCheck
from agent_ops.pipeline_checkout import branch_head as _branch_head
from agent_ops.pipeline_checkout import (
    check_primary_checkout as _check_primary_checkout,
)
from agent_ops.pipeline_checkout import verify_clean_commit as verify_clean_commit
from agent_ops.pipeline_checkout import worktree_clean as _worktree_clean


@dataclass(frozen=True)
class LandOptions:
    """Target branch and optional remote push settings for fast-forward landing."""

    commit: str
    target_branch: str
    push: bool = False
    remote: str = "origin"
    state_dir: Path | None = None
    pipeline_hold: str = ""
    local_only: bool = False


@dataclass(frozen=True)
class LandResult:
    """Outcome of fast-forward merging a reviewed commit into the target branch."""

    ok: bool
    pushed: bool = False
    detail: str = ""


def _already_landed(repo: str, target: str, commit: str, git: Runner) -> bool:
    ref = f"refs/heads/{target}"
    return git(["-C", repo, "merge-base", "--is-ancestor", commit, ref]).returncode == 0


def _ff_merge(repo: str, target: str, commit: str, git: Runner) -> str:
    target_ref = f"refs/heads/{target}"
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


def _merge_reviewed(rec: DispatchWorktree, opts: LandOptions, git: Runner) -> str:
    """Use up any hook grant, then fast-forward to the reviewed commit."""
    diff = (f"refs/heads/{opts.target_branch}", opts.commit)
    where = (rec.dispatch_id, rec.repo)
    why = hook_change.merge_refusal(git, where, diff, opts.state_dir, use=True)
    return why or _ff_merge(rec.repo, opts.target_branch, opts.commit, git)


def _finalize_worktree(
    rec: DispatchWorktree,
    git: Runner,
    state_dir: Path | None,
    pipeline_hold: str = "",
    *,
    landed: str = "",
) -> None:
    dispatch_worktree_store.finish_records(
        rec.dispatch_id, "merged", state_dir, landed=landed
    )
    if pipeline_hold:
        dispatch_worktree.pipeline_hold(
            rec.dispatch_id, pipeline_hold, state_dir, release=True
        )
    if not dispatch_worktree_finish.keeps_nested_tree(rec, state_dir):
        ref = f"refs/heads/{rec.branch}"
        if why := dispatch_worktree_finish.removal_refusal(rec, ref, git, state_dir):
            oid = _branch_head(git, rec.repo, rec.branch)
            dispatch_worktree_finish.report_kept_worktree(rec, oid, why, state_dir)
        else:
            _ = git(["-C", rec.repo, "branch", "-d", rec.branch])
    for brief in briefs.list_briefs(rec.division, state_dir=state_dir):
        if (
            brief.run_id == rec.dispatch_id
            and dispatch_worktree_store.is_integration_blocker(brief)
        ):
            _ = briefs.resolve_brief(brief.id, state_dir=state_dir)


def _verified_land(
    rec: DispatchWorktree,
    opts: LandOptions,
    git_run: Runner,
    batch: verification_batch.Batch,
) -> LandResult:
    if batch.pending():
        return LandResult(False, detail="A verification batch is pending on master.")
    initial = batch.tip()
    if verification_batch.enabled(batch):
        if _branch_head(git_run, rec.repo, rec.branch) != opts.commit:
            return LandResult(False, detail="Reviewed worker tip changed.")
        if held := dispatch_worktree.pipeline_hold_refusal(
            rec, opts.target_branch, git_run, opts.state_dir, opts.pipeline_hold
        ):
            return LandResult(False, detail=held.describe())
        result = verification_batch_checks.verify(batch, opts.commit)
        if not result.passed:
            detail = f"Full verification failed. See {result.log}"
            return LandResult(False, detail=detail)
    return _land(rec, opts, git_run, batch, initial)


def fast_forward_land(
    rec: DispatchWorktree,
    opts: LandOptions,
    git: Runner | None = None,
) -> LandResult:
    """Fast-forward merge ``opts.commit`` into ``opts.target_branch`` and push when required."""
    git_run = local_publication.landing_git(
        make_runner("git") if git is None else git, local_only=opts.local_only
    )
    if (
        opts.push
        and local_publication.publication_mode(rec.repo, git_run) == "local-only"
    ):
        detail = (
            f"`{local_publication.LOCAL_ONLY_KEY}` is set for {rec.repo}; "
            "land without --push."
        )
        return LandResult(False, detail=detail)
    batch = verification_batch.tracked_batch(
        Path(rec.repo), opts.target_branch, git_run
    )
    if batch is None:
        if opts.target_branch == "master":
            detail = "Cannot resolve repository verification state."
            return LandResult(False, detail=detail)
        return _land(rec, opts, git_run, None, "")
    try:
        with batch.lease():
            return _verified_land(rec, opts, git_run, batch)
    except BlockingIOError:
        return LandResult(False, detail="Another integration owns the target.")
    except (ValueError, OSError) as exc:
        return LandResult(False, detail=f"Cannot verify pipeline landing: {exc}")


def _land(
    rec: DispatchWorktree,
    opts: LandOptions,
    git_run: Runner,
    batch: verification_batch.Batch | None,
    initial: str,
) -> LandResult:
    detail = ""
    remote = opts.remote if opts.push else "origin"
    with dispatch_worktree.dispatch_lock(Path(rec.repo), opts.state_dir):
        dispatch_worktree.require_launch_state(rec.division, opts.state_dir)
        # Read before the merge moves the target.
        span = f"refs/heads/{opts.target_branch}..{opts.commit}"
        own = git_run(["-C", rec.repo, "rev-list", "--no-merges", "-n", "1", span])
        landed = opts.commit if own.stdout.strip() else ""
        if batch is not None and (batch.tip() != initial or batch.pending()):
            detail = "Target changed during pipeline verification."
        elif not _worktree_clean(git_run, rec.worktree):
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
        elif scope_error := dispatch_worktree_target.write_scope_error(
            rec, opts.target_branch, opts.commit, git_run, opts.state_dir
        ):
            detail = scope_error
        elif push_held := dispatch_worktree_target.push_hold_detail(
            rec.repo,
            opts.target_branch,
            git_run,
            remote=remote,
            state_dir=opts.state_dir,
        ):
            detail = push_held[0]
        elif _already_landed(rec.repo, opts.target_branch, opts.commit, git_run):
            return _finish_existing(rec, opts, git_run)
        elif not (detail := _merge_reviewed(rec, opts, git_run)):
            _finalize_worktree(
                rec, git_run, opts.state_dir, opts.pipeline_hold, landed=landed
            )
        if detail:
            return LandResult(False, detail=detail)
        return _publish(rec, opts, git_run, remote)


def _finish_existing(
    rec: DispatchWorktree, opts: LandOptions, git_run: Runner
) -> LandResult:
    if opts.push:
        detail = dispatch_worktree_target.publication_error(
            rec.repo, opts.target_branch, opts.commit, git_run, remote=opts.remote
        )
        if detail:
            return LandResult(False, detail=detail)
    _finalize_worktree(rec, git_run, opts.state_dir, opts.pipeline_hold)
    return LandResult(True)


def _publish(
    rec: DispatchWorktree, opts: LandOptions, git_run: Runner, remote: str
) -> LandResult:
    if not opts.push and not dispatch_worktree_target.should_push_target(
        rec.repo, opts.target_branch, git_run, remote=remote
    ):
        return LandResult(True)
    pushed, detail, _ = dispatch_worktree_target.push_landed_target(
        rec,
        (opts.target_branch, opts.commit),
        git_run,
        remote=remote,
        state_dir=opts.state_dir,
    )
    return LandResult(not detail, pushed=pushed, detail=detail)
