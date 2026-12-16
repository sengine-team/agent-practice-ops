"""Deterministic clean merge, worktree cleanup, and conflict escalation."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, merge_hold_gate, token_usage
from agent_ops import dispatch_worktree_store as _store
from agent_ops.commands import Runner, make_runner, merge_commit, merge_failure
from agent_ops.dispatch_worktree_gate import before_other_refusals, protected_refusal
from agent_ops.dispatch_worktree_target import (
    check_checkout,
    commit_refusal,
    defer_integration,
    integration_branch,
    merge_readiness,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from contextlib import AbstractContextManager

    from agent_ops.commands import MergeFailure
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

_FINISHED_STATUSES = frozenset({"done", "idle", "exited", "stopped"})


def dispatch_lock(
    repo: Path, state_dir: Path | None = None
) -> AbstractContextManager[None]:
    """Serialize dispatch launch and landing decisions for one repository."""
    state = divisions.state_path() if state_dir is None else state_dir
    key = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()
    return divisions.file_lock(state / "locks" / f"dispatch-{key}")


pipeline_hold = merge_hold_gate.pipeline_hold


def merge_hold_refusal(
    rec: DispatchWorktree,
    target: str,
    git: Runner,
    state_dir: Path | None,
    *,
    tip: str = "",
) -> merge_hold_gate.Hold | None:
    """Return the open hold for the final merge of ``rec`` into ``target``."""
    keys = (rec.dispatch_id, rec.branch)
    diff = (f"refs/heads/{target}", tip or f"refs/heads/{rec.branch}")
    return merge_hold_gate.refusal(keys, rec.repo, diff, git, state_dir=state_dir)


def pipeline_hold_refusal(
    rec: DispatchWorktree, target: str, git: Runner, state_dir: Path | None, reason: str
) -> merge_hold_gate.Hold | None:
    keys, diff = (
        (rec.dispatch_id, rec.branch),
        (f"refs/heads/{target}", f"refs/heads/{rec.branch}"),
    )
    return merge_hold_gate.refusal_for((keys, rec.repo, diff, reason), git, state_dir)


def _is_tracked_clean(path: Path, git_run: Runner) -> bool:
    check = git_run(["-C", str(path), "status", "--porcelain", "--untracked-files=no"])
    return check.returncode == 0 and not check.stdout.strip()


def _readiness_check(
    rec: DispatchWorktree, statuses: Mapping[str, str], git_run: Runner
) -> IntegrateResult | None:
    if rec.agent in statuses and statuses[rec.agent] not in _FINISHED_STATUSES:
        return rec.result("pending", "agent active")
    wt, repo = Path(rec.worktree), Path(rec.repo)
    if not wt.is_dir() or not repo.is_dir():
        return rec.result("missing", "worktree missing")
    if not _is_tracked_clean(wt, git_run):
        return rec.result("deferred", "dirty worktree")
    ahead = git_run(
        ["-C", str(wt), "rev-list", "--max-count=1", f"{rec.base_commit}..HEAD"]
    )
    if ahead.returncode != 0 or not ahead.stdout.strip():
        return rec.result("pending", "no commits ahead")
    return None


def _finalize_clean_merge(
    rec: DispatchWorktree, oid: str, git_run: Runner, state_dir: Path | None
) -> IntegrateResult:
    _store.finish_records(rec.dispatch_id, "merged", state_dir)
    removed = git_run(["-C", rec.repo, "worktree", "remove", rec.worktree])
    if removed.returncode == 0:
        # Not `branch -d`: it checks HEAD, which may not be the integration branch.
        ref = f"refs/heads/{rec.branch}"
        _ = git_run(["-C", rec.repo, "update-ref", "-d", ref, oid])
    for brief in briefs.list_briefs(rec.division, state_dir=state_dir):
        if brief.run_id == rec.dispatch_id and _store.is_integration_blocker(brief):
            _ = briefs.resolve_brief(brief.id, state_dir=state_dir)
    _ = token_usage.attribute_dispatch(
        rec.dispatch_id, division=rec.division, repo=rec.repo, state_dir=state_dir
    )
    return rec.result("merged")


def _abort_merge(rec: DispatchWorktree, git_run: Runner, *, hook_failed: bool) -> str:
    if hook_failed:
        # Abort refuses to discard unstaged edits on paths the merge touched.
        _ = git_run(["-C", rec.repo, "restore", "--worktree", "--", ":/"])
    aborted = git_run(["-C", rec.repo, "merge", "--abort"])
    pending = git_run(["-C", rec.repo, "rev-parse", "--verify", "-q", "MERGE_HEAD"])
    if pending.returncode == 1 and _is_tracked_clean(Path(rec.repo), git_run):
        return "Main checkout left clean."
    return f"Main checkout cleanup could not be verified. {aborted.stderr.strip()}"


def _escalate_failure(
    rec: DispatchWorktree,
    git_run: Runner,
    failure: MergeFailure,
    state_dir: Path | None,
) -> IntegrateResult:
    outcome = "conflict" if failure.kind == "conflict" else "failed"
    cfiles = failure.paths if outcome == "conflict" else ()
    label = {
        "conflict": "Merge conflict",
        "hook": "Merge commit hook failure",
        "merge": "Merge failed",
    }[failure.kind]
    detail = ", ".join(cfiles) if cfiles else failure.detail
    cleanup = _abort_merge(rec, git_run, hook_failed=failure.kind == "hook")
    summary = f"{label} integrating branch `{rec.branch}` from worktree `{rec.worktree}` into `{rec.repo}`: {detail}. {cleanup} Worker worktree and branch kept."
    inp = briefs.BriefInput(
        rec.division,
        f"{label} in dispatch {rec.dispatch_id}",
        summary,
        "blocker",
        Path(rec.repo).name,
        rec.dispatch_id,
    )
    brief = briefs.add_brief(inp, state_dir=state_dir)
    _store.upsert_record(
        replace(rec, status=outcome, conflict_files=cfiles, brief_id=brief.id),
        state_dir,
    )
    return replace(
        rec.result(outcome, detail, brief_id=brief.id), conflict_files=cfiles
    )


def _integrate_ready(
    rec: DispatchWorktree, git: Runner | None, state_dir: Path | None
) -> IntegrateResult:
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
    if contained.returncode == 0:
        # Already landed: no checkout of the integration branch is needed.
        return _finalize_clean_merge(rec, oid, git_run, state_dir)
    if contained.returncode != 1:
        return rec.result(
            "deferred",
            "cannot verify dispatch branch ancestry against integration branch",
        )
    blocked = check_checkout(rec, target, git_run, state_dir)
    return blocked or _integrate_on_target(rec, target, oid, git, state_dir)


def _integrate_on_target(
    rec: DispatchWorktree,
    target: str,
    oid: str,
    git: Runner | None,
    state_dir: Path | None,
) -> IntegrateResult:
    git_run = make_runner("git") if git is None else git
    blocked = merge_readiness(rec, target, git_run, state_dir)
    if blocked is not None:
        return blocked
    refused = commit_refusal(rec, oid, state_dir)
    if refused is not None:
        return refused
    protected = protected_refusal(rec, target, oid, git_run, state_dir)
    if protected is not None:
        return protected
    if held := merge_hold_refusal(rec, target, git_run, state_dir, tip=oid):
        return rec.result("pending", held.describe(), brief_id=held.id)
    merged, hooks = merge_commit(rec.repo, oid, git=git)
    if merged.returncode == 0:
        return _finalize_clean_merge(rec, oid, git_run, state_dir)
    failure = merge_failure(git_run, rec.repo, merged, hooks)
    return _escalate_failure(rec, git_run, failure, state_dir)


def integrate_dispatch(
    rec: DispatchWorktree,
    *,
    herdr: Runner | None = None,
    git: Runner | None = None,
    state_dir: Path | None = None,
    agent_statuses: Mapping[str, str] | None = None,
) -> IntegrateResult:
    """Merge a finished build worktree or report why integration was blocked."""
    with dispatch_lock(Path(rec.repo), state_dir):
        statuses = (
            agent_statuses
            if agent_statuses is not None
            else _store.live_agent_statuses(
                make_runner("herdr") if herdr is None else herdr
            )
        )
        if statuses is None:
            return rec.result("deferred", "herdr down")
        git_run = make_runner("git") if git is None else git
        blocked = _readiness_check(rec, statuses, git_run)
        return blocked if blocked is not None else _integrate_ready(rec, git, state_dir)
