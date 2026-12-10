"""Deterministic clean merge, worktree cleanup, and conflict escalation."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops import dispatch_worktree_store as _store
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult

_FINISHED_STATUSES = frozenset({"done", "idle", "exited", "stopped"})


def _is_tracked_clean(path: Path, git_run: Runner) -> bool:
    check = git_run(["-C", str(path), "status", "--porcelain", "--untracked-files=no"])
    return check.returncode == 0 and not check.stdout.strip()


def _has_commits_ahead(worktree: Path, base_commit: str, git_run: Runner) -> bool:
    result = git_run(
        ["-C", str(worktree), "rev-list", "--max-count=1", f"{base_commit}..HEAD"]
    )
    return result.returncode == 0 and bool(result.stdout.strip())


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
    if not _has_commits_ahead(wt, rec.base_commit, git_run):
        return rec.result("pending", "no commits ahead")
    return None


def _gate_readiness(
    rec: DispatchWorktree, state_dir: Path | None
) -> IntegrateResult | None:
    reports = [
        brief
        for brief in _store.worker_reports(state_dir, rec.division)
        if brief.run_id == rec.dispatch_id
    ]
    gate = next((brief for brief in reports if brief.severity != "decision"), None)
    if gate is not None and gate.severity == "info":
        return None
    detail = "waiting for worker gate brief"
    decision_id = ""
    if reports and reports[0].severity == "decision":
        decision_id = reports[0].id
        detail += " (last worker brief was a decision)"
    return rec.result("pending", detail, brief_id=decision_id)


def _main_readiness(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    main = git_run(["-C", rec.repo, "status", "--porcelain", "--untracked-files=no"])
    if main.returncode != 0:
        return rec.result("deferred", "cannot read main repo status")
    if not main.stdout.strip():
        return None
    brief = briefs.add_brief(
        briefs.BriefInput(
            division=rec.division,
            title=f"{_store.DIRTY_BLOCKER_PREFIX}{Path(rec.repo).name}",
            summary=(
                f"Tracked changes in the main checkout at `{rec.repo}` are blocking "
                "dispatch integration. Review them with `git status`. Integration "
                "will retry once the checkout is clean."
            ),
            severity="blocker",
            repo=Path(rec.repo).name,
            run_id=rec.dispatch_id,
        ),
        state_dir=state_dir,
        reuse_open=True,
    )
    return rec.result("deferred", "main repo dirty", brief_id=brief.id)


def _finalize_clean_merge(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult:
    removed = git_run(["-C", rec.repo, "worktree", "remove", rec.worktree])
    if removed.returncode == 0:
        _ = git_run(["-C", rec.repo, "branch", "-d", rec.branch])
    for brief in briefs.list_briefs(rec.division, state_dir=state_dir):
        if brief.run_id == rec.dispatch_id and _store.is_dirty_blocker(brief):
            _ = briefs.resolve_brief(brief.id, state_dir=state_dir)
    _store.upsert_record(replace(rec, status="merged"), state_dir)
    return rec.result("merged")


def _escalate_conflict(
    rec: DispatchWorktree, git_run: Runner, stderr: str, state_dir: Path | None
) -> IntegrateResult:
    diff = git_run(["-C", rec.repo, "diff", "--name-only", "--diff-filter=U"])
    cfiles = tuple(ln.strip() for ln in diff.stdout.splitlines() if ln.strip())
    _ = git_run(["-C", rec.repo, "merge", "--abort"])
    files_text = ", ".join(cfiles) if cfiles else (stderr.strip() or "unknown")
    summary = (
        f"Merge conflict integrating branch `{rec.branch}` from worktree "
        f"`{rec.worktree}` into `{rec.repo}`: {files_text}. "
        "Main checkout left clean (`git merge --abort`); worktree and branch kept."
    )
    brief = briefs.add_brief(
        briefs.BriefInput(
            division=rec.division,
            title=f"Merge conflict in dispatch {rec.dispatch_id}",
            summary=summary,
            severity="blocker",
            repo=Path(rec.repo).name,
            run_id=rec.dispatch_id,
        ),
        state_dir=state_dir,
    )
    _store.upsert_record(
        replace(rec, status="conflict", conflict_files=cfiles, brief_id=brief.id),
        state_dir,
    )
    return _store.IntegrateResult(
        rec.dispatch_id, "conflict", rec.branch, rec.repo, cfiles, brief.id, files_text
    )


def _integrate_ready(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult:
    branch_ref = f"refs/heads/{rec.branch}"
    contained = git_run(
        ["-C", rec.repo, "merge-base", "--is-ancestor", branch_ref, "HEAD"]
    )
    if contained.returncode == 0:
        return _finalize_clean_merge(rec, git_run, state_dir)
    if contained.returncode != 1:
        return rec.result(
            "deferred", "cannot verify dispatch branch ancestry against target HEAD"
        )
    blocked = _main_readiness(rec, git_run, state_dir)
    if blocked is not None:
        return blocked
    merged = git_run(["-C", rec.repo, "merge", "--no-ff", "--no-edit", branch_ref])
    if merged.returncode == 0:
        return _finalize_clean_merge(rec, git_run, state_dir)
    return _escalate_conflict(rec, git_run, merged.stderr, state_dir)


def integrate_dispatch(
    rec: DispatchWorktree,
    *,
    herdr: Runner | None = None,
    git: Runner | None = None,
    state_dir: Path | None = None,
    agent_statuses: Mapping[str, str] | None = None,
) -> IntegrateResult:
    """Merge a finished build worktree cleanly, or abort and escalate conflicts."""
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
    blocked = _readiness_check(rec, statuses, git_run) or _gate_readiness(
        rec, state_dir
    )
    return blocked if blocked is not None else _integrate_ready(rec, git_run, state_dir)
