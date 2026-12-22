"""Deterministic clean merge, worktree cleanup, and conflict escalation."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    merge_hold_gate,
    verification_batch,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.dispatch_worktree_finish import (
    finalize_clean_merge,
)
from agent_ops.dispatch_worktree_gate import (
    before_other_refusals,
)
from agent_ops.dispatch_worktree_readiness import (
    check_checkout,
    defer_integration,
)
from agent_ops.dispatch_worktree_run import is_completed_run
from agent_ops.dispatch_worktree_store import dispatch_lock, live_agent_statuses
from agent_ops.dispatch_worktree_target import (
    integration_branch,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

from agent_ops.dispatch_merge_candidate import Candidate as _Candidate
from agent_ops.dispatch_merge_candidate import (
    integrate_on_target as _integrate_on_target,
)

pipeline_hold = merge_hold_gate.pipeline_hold


def integrate_dispatch(
    rec: DispatchWorktree,
    *,
    herdr: Runner | None = None,
    git: Runner | None = None,
    state_dir: Path | None = None,
    agent_statuses: Mapping[str, str] | None = None,
) -> IntegrateResult:
    """Merge a finished build worktree or report why integration was blocked."""
    from agent_ops.dispatch_worktree_batch import integrate_locked_group

    with ExitStack() as lock:
        _ = lock.enter_context(dispatch_lock(Path(rec.repo), state_dir))
        statuses = (
            agent_statuses
            if agent_statuses is not None
            else live_agent_statuses(make_runner("herdr") if herdr is None else herdr)
        )
        if statuses is None:
            return rec.result("deferred", "herdr down")
        results = integrate_locked_group(lock, [rec], statuses, git, state_dir)
        return next(
            (result for result in results if result.dispatch_id == rec.dispatch_id),
            rec.result("pending", "another batch member is being resolved"),
        )


def _ancestry_result(
    rec: DispatchWorktree, oid: str, git_run: Runner, state_dir: Path | None, code: int
) -> IntegrateResult | None:
    if code == 0:
        return finalize_clean_merge(rec, oid, git_run, state_dir)
    if code != 1:
        return rec.result(
            "deferred",
            "cannot verify dispatch branch ancestry against integration branch",
        )
    return None


def integrate_ready(
    rec: DispatchWorktree,
    git: Runner | None,
    state_dir: Path | None,
    batch: verification_batch.Batch | None = None,
) -> IntegrateResult:
    from agent_ops import merge_holds

    if merge_holds.fenced(rec.dispatch_id):
        return rec.result("deferred", "retired dispatch")
    git_run = make_runner("git") if git is None else git
    try:
        target = integration_branch(rec.repo, git_run)
    except ValueError as err:
        return defer_integration(
            rec, "integration branch could not be determined", str(err), state_dir
        )
    branch_ref = f"refs/heads/{rec.branch}"
    tip = git_run(["-C", rec.repo, "rev-parse", "--verify", "-q", branch_ref])
    oid = tip.stdout.strip() or branch_ref
    contained = git_run(
        ["-C", rec.repo, "merge-base", "--is-ancestor", oid, f"refs/heads/{target}"]
    )
    early = before_other_refusals(rec, target, oid, git_run, state_dir)
    if early is not None:
        return early
    candidate = _Candidate(rec, target, oid, batch.tip() if batch is not None else "")
    if rejection := _batch_refusal(candidate, batch, contained.returncode):
        return rejection
    if result := _ancestry_result(rec, oid, git_run, state_dir, contained.returncode):
        return result
    blocked = check_checkout(rec, target, git_run, state_dir)
    return blocked or _integrate_on_target(candidate, git, state_dir, batch)


def _batch_refusal(
    candidate: _Candidate, batch: verification_batch.Batch | None, ancestry: int
) -> IntegrateResult | None:
    rec = candidate.record
    if is_completed_run(rec) and (batch is None or ancestry == 0):
        return rec.result(
            "pending", "registered run requires landing through a verification batch"
        )
    if batch is not None and batch.retired(rec.dispatch_id, candidate.commit):
        return rec.result(
            "pending", "reverted candidate must be reapplied on the recovery tip"
        )
    return None
