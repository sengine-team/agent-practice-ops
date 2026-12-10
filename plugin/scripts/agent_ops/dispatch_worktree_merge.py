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


def _commits_ahead(worktree: Path, base_commit: str, git_run: Runner) -> int:
    counted = git_run(
        ["-C", str(worktree), "rev-list", "--count", f"{base_commit}..HEAD"]
    )
    if counted.returncode != 0:
        return 0
    try:
        return int(counted.stdout.strip())
    except ValueError:
        return 0


def _readiness_check(
    rec: DispatchWorktree, statuses: Mapping[str, str], git_run: Runner
) -> IntegrateResult | None:
    if rec.agent in statuses and statuses[rec.agent] not in _FINISHED_STATUSES:
        return _store.IntegrateResult(
            rec.dispatch_id, "pending", rec.branch, rec.repo, detail="agent active"
        )
    wt, repo = Path(rec.worktree), Path(rec.repo)
    if not wt.is_dir() or not repo.is_dir():
        return _store.IntegrateResult(
            rec.dispatch_id, "missing", rec.branch, rec.repo, detail="worktree missing"
        )
    if not _is_tracked_clean(wt, git_run):
        return _store.IntegrateResult(
            rec.dispatch_id, "deferred", rec.branch, rec.repo, detail="dirty worktree"
        )
    if _commits_ahead(wt, rec.base_commit, git_run) < 1:
        return _store.IntegrateResult(
            rec.dispatch_id, "pending", rec.branch, rec.repo, detail="no commits ahead"
        )
    return None


def worker_reports(
    state_dir: Path | None, division: str | None = None
) -> list[briefs.Brief]:
    """Return manually filed worker results, newest first."""
    return [
        brief
        for brief in briefs.list_briefs(
            division, include_resolved=True, state_dir=state_dir
        )
        if brief.is_worker_result
    ]


def _worker_reported_success(rec: DispatchWorktree, state_dir: Path | None) -> bool:
    reports = worker_reports(state_dir, rec.division)
    latest = next(
        (
            brief
            for brief in reports
            if brief.run_id == rec.dispatch_id and brief.severity in ("info", "blocker")
        ),
        None,
    )
    return latest is not None and latest.severity == "info"


def _main_readiness(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    if not _worker_reported_success(rec, state_dir):
        return _store.IntegrateResult(
            rec.dispatch_id,
            "pending",
            rec.branch,
            rec.repo,
            detail="waiting for worker gate brief",
        )
    main = git_run(["-C", rec.repo, "status", "--porcelain", "--untracked-files=no"])
    if main.returncode != 0:
        return _store.IntegrateResult(
            rec.dispatch_id,
            "deferred",
            rec.branch,
            rec.repo,
            detail="cannot read main repo status",
        )
    if not main.stdout.strip():
        return None
    brief = briefs.add_brief(
        briefs.BriefInput(
            division=rec.division,
            title=f"Dispatch integration deferred for {Path(rec.repo).name}",
            summary=(
                f"Tracked changes in the main checkout at `{rec.repo}` are blocking "
                "dispatch integration. Review them with `git status`. Integration "
                "will retry once the checkout is clean."
            ),
            severity="blocker",
            repo=Path(rec.repo).name,
        ),
        state_dir=state_dir,
        reuse_open=True,
    )
    return _store.IntegrateResult(
        rec.dispatch_id,
        "deferred",
        rec.branch,
        rec.repo,
        brief_id=brief.id,
        detail="main repo dirty",
    )


def _finalize_clean_merge(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult:
    _ = git_run(["-C", rec.repo, "worktree", "remove", "--force", rec.worktree])
    _ = git_run(["-C", rec.repo, "branch", "-d", rec.branch])
    _store.upsert_record(replace(rec, status="merged"), state_dir)
    return _store.IntegrateResult(rec.dispatch_id, "merged", rec.branch, rec.repo)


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
        return _store.IntegrateResult(
            rec.dispatch_id, "deferred", rec.branch, rec.repo, detail="herdr down"
        )
    git_run = make_runner("git") if git is None else git
    blocked = _readiness_check(rec, statuses, git_run) or _main_readiness(
        rec, git_run, state_dir
    )
    if blocked is not None:
        return blocked
    merged = git_run(["-C", rec.repo, "merge", "--no-ff", "--no-edit", rec.branch])
    if merged.returncode == 0:
        return _finalize_clean_merge(rec, git_run, state_dir)
    return _escalate_conflict(rec, git_run, merged.stderr, state_dir)


def integrate_completed(
    *,
    herdr: Runner | None = None,
    git: Runner | None = None,
    state_dir: Path | None = None,
) -> list[IntegrateResult]:
    """Integrate all finished active build-dispatch worktrees."""
    active = [rec for rec in _store.load_worktrees(state_dir) if rec.status == "active"]
    if not active:
        return []
    statuses = _store.live_agent_statuses(
        make_runner("herdr") if herdr is None else herdr
    )
    if statuses is None:
        return []
    git_run = make_runner("git") if git is None else git
    return [
        integrate_dispatch(
            rec, git=git_run, state_dir=state_dir, agent_statuses=statuses
        )
        for rec in active
    ]
