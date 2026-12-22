"""Deterministic build -> review -> land pipeline for ``agent-ops pipeline``."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_worker,
    dispatch_worktree,
    herdr_launch,
    pipeline_briefs,
    pipeline_git,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops import briefs
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree

DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_TIMEOUT = "2h"
parse_duration_seconds = pipeline_briefs.parse_duration_seconds
review_brief_is_clean = pipeline_briefs.review_brief_is_clean
build_review_prompt = pipeline_briefs.build_review_prompt
default_review_kind = pipeline_briefs.default_review_kind
recorded_build = pipeline_briefs.recorded_build
STRENGTHS = ("fast", "balanced", "max", "frontier")
EFFORTS = ("low", "medium", "high", "xhigh")


@dataclass(frozen=True)
class PipelineOptions:
    """Parameters driving one deterministic build -> review -> land pipeline."""

    repo: str = ""
    task: str = ""
    dispatch_id: str = ""
    kind: str = ""
    model: str | None = None
    strength: str = ""
    effort: str = ""
    name: str = ""
    permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS
    review_kind: str = ""
    review_model: str | None = None
    review_strength: str = ""
    review_effort: str = ""
    review_task: str = ""
    review_permissions: str | herdr_launch.PermSpec = herdr_launch.DEFAULT_PERMISSIONS
    base_branch: str = ""
    poll_interval: float = DEFAULT_POLL_INTERVAL
    timeout_seconds: float = 7200.0
    push: bool = False
    remote: str = "origin"
    local_only: bool = False
    design: str = ""
    scope: str = ""


@dataclass(frozen=True)
class PipelineDeps:
    """Injectable collaborators for deterministic testing of ``run_pipeline``."""

    dispatch_fn: Callable[
        [dispatch_worker.DispatchOptions], dispatch_worker.DispatchResult
    ] = dispatch_worker.dispatch_worker
    git: Runner | None = None
    state_dir: Path | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    on_stage: Callable[[str], None] | None = None
    builder_kind: str = ""
    original_task: str = ""


@dataclass(frozen=True)
class PipelineResult:
    """Structured outcome of a ``build -> review -> land`` pipeline run."""

    ok: bool
    stage: str
    build_dispatch_id: str = ""
    review_dispatch_id: str = ""
    repo: str = ""
    target_branch: str = ""
    commit: str = ""
    build_brief_id: str = ""
    review_brief_id: str = ""
    pushed: bool = False
    local_only: bool = False
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "stage": self.stage,
            "build_dispatch_id": self.build_dispatch_id,
            "review_dispatch_id": self.review_dispatch_id,
            "repo": self.repo,
            "target_branch": self.target_branch,
            "commit": self.commit,
            "build_brief_id": self.build_brief_id,
            "review_brief_id": self.review_brief_id,
            "pushed": self.pushed,
            "local_only": self.local_only,
            "detail": self.detail,
        }


def _emit(deps: PipelineDeps, message: str) -> None:
    if deps.on_stage is not None:
        deps.on_stage(message)


def _find_worktree(dispatch_id: str, state_dir: Path | None) -> DispatchWorktree | None:
    return next(
        (
            rec
            for rec in dispatch_worktree.load_worktrees(state_dir)
            if rec.dispatch_id == dispatch_id
        ),
        None,
    )


def _wait_brief(
    dispatch_id: str, division: str, opts: PipelineOptions, deps: PipelineDeps
) -> briefs.Brief | None:
    cfg = pipeline_briefs.PollConfig(
        state_dir=deps.state_dir,
        poll_interval=opts.poll_interval,
        timeout_seconds=opts.timeout_seconds,
        sleep=deps.sleep,
        clock=deps.clock,
    )
    return pipeline_briefs.poll_completion_brief(dispatch_id, division, cfg)


def pipeline_hold_reason(repo: str) -> str:
    """Return the merge-hold reason keeping ``tick-dispatches`` off a pipeline build."""
    raw = Path(repo).expanduser()
    name = raw.resolve().name if raw.exists() else raw.name
    return f"pipeline:{name or repo}:review"


def _fail_open(error: PipelineResult) -> tuple[None, str, str, str, PipelineResult]:
    return None, "", "", "", error


def _resolve_build_worktree(
    opts: PipelineOptions, deps: PipelineDeps
) -> tuple[DispatchWorktree | None, str, str, str, PipelineResult | None]:
    if opts.dispatch_id:
        rec = _find_worktree(opts.dispatch_id, deps.state_dir)
        if rec is None:
            return _fail_open(
                PipelineResult(
                    False,
                    "dispatch",
                    build_dispatch_id=opts.dispatch_id,
                    detail=f"No build dispatch worktree found for {opts.dispatch_id}.",
                )
            )
        if rec.status != "active":
            return _fail_open(
                PipelineResult(
                    False,
                    "dispatch",
                    build_dispatch_id=rec.dispatch_id,
                    repo=rec.repo,
                    detail=f"Build dispatch {rec.dispatch_id} is already {rec.status}.",
                )
            )
        hold_reason = pipeline_hold_reason(rec.repo)
        dispatch_worktree.pipeline_hold(rec.dispatch_id, hold_reason, deps.state_dir)
        _emit(deps, f"attached to build {rec.dispatch_id} in {rec.worktree}")
        task, kind = pipeline_briefs.recorded_build(rec.dispatch_id, deps.state_dir)
        return rec, hold_reason, kind or opts.kind, task or opts.task, None
    hold_reason = pipeline_hold_reason(opts.repo)
    res = deps.dispatch_fn(
        dispatch_worker.DispatchOptions(
            repo=opts.repo,
            task=opts.task,
            mode="build",
            kind=opts.kind,
            name=opts.name,
            permissions=opts.permissions,
            model=opts.model,
            strength=opts.strength,
            effort=opts.effort,
            hold_reason=hold_reason,
            design=opts.design,
            scope=opts.scope,
        )
    )
    if res.error:
        return _fail_open(
            PipelineResult(False, "dispatch", repo=str(res.repo), detail=res.error)
        )
    rec = _find_worktree(res.dispatch_id, deps.state_dir) if res.dispatch_id else None
    if rec is None:
        return _fail_open(
            PipelineResult(
                False,
                "dispatch",
                build_dispatch_id=res.dispatch_id,
                repo=str(res.repo),
                detail="Build dispatch did not record an isolated git worktree.",
            )
        )
    dispatch_worktree.pipeline_hold(rec.dispatch_id, hold_reason, deps.state_dir)
    _emit(deps, f"dispatched build {rec.dispatch_id} ({res.agent}, {res.kind})")
    return rec, hold_reason, res.kind or opts.kind, opts.task, None


def _wait_build_stage(
    rec: DispatchWorktree, opts: PipelineOptions, deps: PipelineDeps
) -> tuple[briefs.Brief | None, PipelineResult | None]:
    build_brief = _wait_brief(rec.dispatch_id, rec.division, opts, deps)
    if build_brief is None:
        return None, PipelineResult(
            False,
            "build",
            build_dispatch_id=rec.dispatch_id,
            repo=rec.repo,
            detail=f"Timed out waiting for build completion brief on {rec.dispatch_id}.",
        )
    if build_brief.severity != "info":
        return None, PipelineResult(
            False,
            "build",
            build_dispatch_id=rec.dispatch_id,
            repo=rec.repo,
            build_brief_id=build_brief.id,
            detail=f"Build filed {build_brief.severity} brief {build_brief.id}: {build_brief.title}",
        )
    _emit(deps, f"build brief received ({build_brief.id}): {build_brief.title}")
    return build_brief, None


def _run_review_stage(
    rec: DispatchWorktree,
    check: pipeline_git.CommitCheck,
    build_brief: briefs.Brief,
    opts: PipelineOptions,
    deps: PipelineDeps,
) -> tuple[str, briefs.Brief | None, PipelineResult | None]:
    review_kind = opts.review_kind or (
        "" if opts.review_model else default_review_kind(deps.builder_kind)
    )
    review_res = deps.dispatch_fn(
        dispatch_worker.DispatchOptions(
            repo=rec.repo,
            task=build_review_prompt(
                rec,
                check.commit,
                build_brief,
                opts.review_task,
                original_task=deps.original_task,
            ),
            mode="review",
            kind=review_kind,
            name=f"review-{rec.dispatch_id}",
            permissions=opts.review_permissions,
            model=opts.review_model,
            strength=opts.review_strength,
            effort=opts.review_effort,
        )
    )
    if review_res.error or not review_res.dispatch_id:
        detail = review_res.error or "Reviewer dispatch did not return a dispatch ID."
        return (
            "",
            None,
            PipelineResult(
                False,
                "review-dispatch",
                build_dispatch_id=rec.dispatch_id,
                repo=rec.repo,
                target_branch=check.target_branch,
                commit=check.commit,
                build_brief_id=build_brief.id,
                detail=detail,
            ),
        )
    review_id = review_res.dispatch_id
    _emit(
        deps,
        f"dispatched review {review_id} ({review_res.agent}, {review_res.kind}) for {check.commit[:12]}",
    )
    review_brief = _wait_brief(
        review_id, review_res.division or rec.division, opts, deps
    )
    if review_brief is None:
        return (
            review_id,
            None,
            PipelineResult(
                False,
                "review",
                build_dispatch_id=rec.dispatch_id,
                review_dispatch_id=review_id,
                repo=rec.repo,
                target_branch=check.target_branch,
                commit=check.commit,
                build_brief_id=build_brief.id,
                detail=f"Timed out waiting for review brief on {review_id}.",
            ),
        )
    clean, reason = review_brief_is_clean(review_brief)
    if not clean:
        return (
            review_id,
            review_brief,
            PipelineResult(
                False,
                "review",
                build_dispatch_id=rec.dispatch_id,
                review_dispatch_id=review_id,
                repo=rec.repo,
                target_branch=check.target_branch,
                commit=check.commit,
                build_brief_id=build_brief.id,
                review_brief_id=review_brief.id,
                detail=reason,
            ),
        )
    _emit(deps, f"review clean ({review_brief.id}): {review_brief.title}")
    return review_id, review_brief, None


def _publication_note(opts: PipelineOptions, target: str, *, pushed: bool) -> str:
    if opts.local_only:
        return " (not pushed: local-only)"
    remote = opts.remote if opts.push else "origin"
    return f" and pushed to {remote}/{target}" if pushed else ""


def run_pipeline(
    opts: PipelineOptions, deps: PipelineDeps | None = None
) -> PipelineResult:
    """Drive build -> verify commit -> review -> fast-forward merge (+ optional push)."""
    ctx = PipelineDeps() if deps is None else deps
    rec, hold_reason, builder_kind, original_task, err = _resolve_build_worktree(
        opts, ctx
    )
    if err is not None or rec is None:
        return err or PipelineResult(False, "dispatch", detail="No build worktree.")
    build_brief, err = _wait_build_stage(rec, opts, ctx)
    if err is not None or build_brief is None:
        return err or PipelineResult(False, "build", build_dispatch_id=rec.dispatch_id)
    check = pipeline_git.verify_clean_commit(rec, ctx.git, base_branch=opts.base_branch)
    if not check.ok:
        return PipelineResult(
            False,
            "verify",
            build_dispatch_id=rec.dispatch_id,
            repo=rec.repo,
            build_brief_id=build_brief.id,
            detail=check.detail,
        )
    _emit(ctx, f"verified clean commit {check.commit[:12]} -> {check.target_branch}")
    ctx = replace(ctx, builder_kind=builder_kind, original_task=original_task)
    review_id, review_brief, err = _run_review_stage(rec, check, build_brief, opts, ctx)
    if err is not None or review_brief is None:
        return err or PipelineResult(False, "review", build_dispatch_id=rec.dispatch_id)
    land = pipeline_git.fast_forward_land(
        rec,
        pipeline_git.LandOptions(
            commit=check.commit,
            target_branch=check.target_branch,
            push=opts.push,
            remote=opts.remote,
            state_dir=ctx.state_dir,
            pipeline_hold=hold_reason,
            local_only=opts.local_only,
        ),
        ctx.git,
    )
    if not land.ok:
        return PipelineResult(
            False,
            "land",
            build_dispatch_id=rec.dispatch_id,
            review_dispatch_id=review_id,
            repo=rec.repo,
            target_branch=check.target_branch,
            commit=check.commit,
            build_brief_id=build_brief.id,
            review_brief_id=review_brief.id,
            detail=land.detail,
        )
    _emit(
        ctx,
        f"landed {check.commit[:12]} into {check.target_branch}"
        f"{_publication_note(opts, check.target_branch, pushed=land.pushed)}",
    )
    return PipelineResult(
        True,
        "landed",
        build_dispatch_id=rec.dispatch_id,
        review_dispatch_id=review_id,
        repo=rec.repo,
        target_branch=check.target_branch,
        commit=check.commit,
        build_brief_id=build_brief.id,
        review_brief_id=review_brief.id,
        pushed=land.pushed,
        local_only=opts.local_only,
    )
