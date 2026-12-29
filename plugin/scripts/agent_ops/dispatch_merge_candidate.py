"""Dispatch merge candidate."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    verification_batch,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_worktree_churn import churn_refusal
from agent_ops.dispatch_worktree_evidence import tiered_evidence
from agent_ops.dispatch_worktree_finish import (
    escalate_failure,
    finalize_clean_merge,
    push_target,
)
from agent_ops.dispatch_worktree_gate import (
    before_other_refusals,
    merge_hold_refusal,
    protected_refusal,
)
from agent_ops.dispatch_worktree_plan import plan_unit_refusal
from agent_ops.dispatch_worktree_readiness import (
    merge_readiness,
)
from agent_ops.dispatch_worktree_target import (
    commit_refusal,
    push_hold_detail,
    should_push_target,
    write_scope_error,
)
from agent_ops.git_merge_diagnostics import merge_commit, merge_failure
from agent_ops.hook_change import merge_refusal as hook_change_refusal

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


@dataclass(frozen=True)
class Candidate:
    record: DispatchWorktree
    target: str
    commit: str
    target_commit: str


def _pre_merge_block(
    rec: DispatchWorktree,
    target: str,
    oid: str,
    git_run: Runner,
    state_dir: Path | None,
) -> IntegrateResult | None:
    blocked = (
        merge_readiness(rec, target, git_run, state_dir)
        or commit_refusal(rec, oid, state_dir)
        or protected_refusal(rec, target, oid, git_run, state_dir)
        or churn_refusal(rec, target, oid, git_run, state_dir)
        or plan_unit_refusal(rec, oid, state_dir)
    )
    if blocked is not None:
        return blocked
    if held := merge_hold_refusal(rec, target, git_run, state_dir, tip=oid):
        return rec.result("pending", held.describe(), brief_id=held.id)
    if err := write_scope_error(rec, target, oid, git_run, state_dir):
        return rec.result("pending", err)
    if push_held := push_hold_detail(rec.repo, target, git_run, state_dir=state_dir):
        return rec.result("pending", push_held[0], brief_id=push_held[1])
    return None


def _plan_batch_merge(
    candidate: Candidate, batch: verification_batch.Batch
) -> IntegrateResult | None:
    rec = candidate.record
    if candidate.target != batch.target:
        return rec.result("deferred", "integration target changed during the batch")
    previous = batch.tip()
    if previous != candidate.target_commit:
        return rec.result("deferred", "integration tip moved during verification")
    pending = batch.pending()
    if (
        pending
        and pending[-1].merge != previous
        and batch.recovery_dispatch() != rec.dispatch_id
    ):
        return rec.result("deferred", "integration tip moved during the batch")
    batch.record_member(
        "planned",
        verification_batch.Member(rec.dispatch_id, previous, candidate.commit),
    )
    return None


def _batch_changed(
    rec: DispatchWorktree, oid: str, git_run: Runner, state_dir: Path | None
) -> bool:
    from agent_ops import division_pause, merge_holds
    from agent_ops.dispatch_worktree_store import load_worktrees

    current = next(
        (
            row
            for row in load_worktrees(state_dir)
            if row.dispatch_id == rec.dispatch_id
        ),
        None,
    )
    tip = git_run(["-C", rec.repo, "rev-parse", "--verify", f"refs/heads/{rec.branch}"])
    return (
        current != rec
        or rec.division in division_pause.paused()
        or merge_holds.fenced(rec.dispatch_id)
        or tip.returncode != 0
        or tip.stdout.strip() != oid
    )


def integrate_on_target(
    candidate: Candidate,
    git: Runner | None,
    state_dir: Path | None,
    batch: verification_batch.Batch | None,
) -> IntegrateResult:
    rec, target, oid = candidate.record, candidate.target, candidate.commit
    git_run = make_runner("git") if git is None else git
    if blocked := _pre_merge_block(rec, target, oid, git_run, state_dir):
        return blocked
    if git is None and (
        evidence_block := tiered_evidence(
            rec,
            (target, oid),
            git_run,
            state_dir,
            batch=batch,
            force_full=batch is not None
            and (
                batch.recovered(rec.base_commit)
                or batch.recovery_dispatch() == rec.dispatch_id
            ),
        )
    ):
        return evidence_block
    if batch is not None:
        if _batch_changed(rec, oid, git_run, state_dir):
            return rec.result(
                "deferred", "worker or division changed during verification"
            )
        if (
            blocked := before_other_refusals(rec, target, oid, git_run, state_dir)
            or _pre_merge_block(rec, target, oid, git_run, state_dir)
            or _plan_batch_merge(candidate, batch)
        ):
            return blocked
    return _merge_candidate(candidate, git, git_run, state_dir, batch)


def _merge_candidate(
    candidate: Candidate,
    git: Runner | None,
    runner: Runner,
    state_dir: Path | None,
    batch: verification_batch.Batch | None,
) -> IntegrateResult:
    rec, target, oid = candidate.record, candidate.target, candidate.commit
    if why := hook_change_refusal(
        runner,
        (rec.dispatch_id, rec.repo),
        (f"refs/heads/{target}", oid),
        state_dir,
        use=True,
    ):
        return rec.result("pending", why, brief_id="hook-change")
    merged, hooks = merge_commit(rec.repo, oid, git=git)
    if merged.returncode:
        failure = merge_failure(runner, rec.repo, merged, hooks)
        result = escalate_failure(rec, runner, failure, state_dir)
    elif batch is not None:
        result = rec.result("pending", "merged-unverified")
    else:
        result = finalize_clean_merge(rec, oid, runner, state_dir)
        if should_push_target(rec.repo, target, runner):
            result = push_target(rec, target, runner, state_dir)
    if batch is not None:
        _ = batch.recover()
    return result
