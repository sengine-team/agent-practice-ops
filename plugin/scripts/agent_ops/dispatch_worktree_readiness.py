"""Check worktree readiness and record persistent integration deferrals."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs
from agent_ops.brief_records import INTEGRATION_BLOCKER_PREFIX
from agent_ops.commands import make_runner
from agent_ops.dispatch_merge_readiness import scan_ignored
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
    from agent_ops import merge_holds

    if merge_holds.fenced(rec.dispatch_id):
        return rec.result("deferred", "retired dispatch")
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


_LEGACY_CONDITIONS = {
    "The primary checkout ": "integration branch is not checked out",
    "Tracked changes in the main checkout ": "main repo dirty",
    "Could not verify dispatch base ": "dispatch base is not verified on the integration branch",
    "Commit a single integration branch declaration ": "integration branch could not be determined",
}


def _deferred_condition(brief: briefs.Brief) -> str:
    return next(
        (
            detail
            for prefix, detail in _LEGACY_CONDITIONS.items()
            if brief.summary.startswith(prefix)
        ),
        brief.summary.partition("\n")[0],
    )


def _last_deferral(
    rec: DispatchWorktree, state_dir: Path | None
) -> briefs.Brief | None:
    history = briefs.list_briefs(
        rec.division, include_resolved=True, include_archived=True, state_dir=state_dir
    )
    return next(
        (
            b
            for b in history
            if b.run_id == rec.dispatch_id and b.is_integration_blocker
        ),
        None,
    )


def defer_integration(
    rec: DispatchWorktree, detail: str, summary: str, state_dir: Path | None
) -> IntegrateResult:
    previous = _last_deferral(rec, state_dir)
    if previous is not None and (
        _deferred_condition(previous) == detail or previous.summary == summary
    ):
        return rec.result("deferred", detail, brief_id=previous.id)
    brief = briefs.add_brief(
        briefs.BriefInput(
            division=rec.division,
            title=f"{INTEGRATION_BLOCKER_PREFIX}{Path(rec.repo).name}",
            summary=f"{detail}\n{summary}",
            severity="blocker",
            repo=Path(rec.repo).name,
            run_id=rec.dispatch_id,
        ),
        state_dir=state_dir,
    )
    return rec.result("deferred", detail, brief_id=brief.id)


def check_checkout(
    rec: DispatchWorktree, target: str, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    head = git_run(["-C", rec.repo, "symbolic-ref", "-q", "HEAD"])
    branch = head.stdout.strip().removeprefix("refs/heads/")
    if head.returncode == 0 and head.stdout.strip() == f"refs/heads/{target}":
        return None
    current = f"on `{branch}`" if branch else "detached or unavailable"
    return defer_integration(
        rec,
        "integration branch is not checked out",
        f"The primary checkout is {current}. Check out the integration branch `{target}` to retry.",
        state_dir,
    )


def _main_readiness(
    rec: DispatchWorktree, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    main = git_run(["-C", rec.repo, "status", "--porcelain", "--untracked-files=no"])
    if main.returncode != 0:
        return rec.result("deferred", "cannot read main repo status")
    if not main.stdout.strip():
        return None
    return defer_integration(
        rec,
        "main repo dirty",
        f"Tracked changes in the main checkout at `{rec.repo}` are blocking "
        "dispatch integration. Review them with `git status`. Integration "
        "will retry once the checkout is clean.",
        state_dir,
    )


def merge_readiness(
    rec: DispatchWorktree, target: str, git_run: Runner, state_dir: Path | None
) -> IntegrateResult | None:
    blocked = _main_readiness(rec, git_run, state_dir)
    if blocked is not None:
        return blocked
    base = git_run(
        [
            "-C",
            rec.repo,
            "merge-base",
            "--is-ancestor",
            rec.base_commit,
            f"refs/heads/{target}",
        ]
    )
    if base.returncode != 0:
        return defer_integration(
            rec,
            "dispatch base is not verified on the integration branch",
            f"Could not verify dispatch base `{rec.base_commit}` on integration branch `{target}`. "
            "Review the worker commits and integrate them manually if the base has diverged.",
            state_dir,
        )
    return check_checkout(rec, target, git_run, state_dir)


def _inform(
    rec: DispatchWorktree,
    title: str,
    summary: str,
    state_dir: Path | None,
    *,
    work: str = "",
) -> None:
    item = briefs.BriefInput(
        rec.division,
        title,
        summary,
        "info",
        Path(rec.repo).name,
        rec.dispatch_id,
        work=work,
    )
    _ = briefs.file_or_escalate(
        rec.division,
        title,
        lambda: briefs.add_brief(item, reuse_open=True, state_dir=state_dir),
        summary,
    )


def report_kept_worktree(
    rec: DispatchWorktree, oid: str, why: str, state_dir: Path | None
) -> None:
    """Tell the lead once why a merged worktree is still there."""
    title = f"Worktree kept after merge ({rec.dispatch_id})"
    summary = f"Dispatch {rec.dispatch_id} is merged at {oid}, but its worktree `{rec.worktree}` and branch `{rec.branch}` were kept: {why}. Nothing retries this. Run `git -C {shlex.quote(rec.worktree)} status --ignored`, save what matters, then remove the worktree and branch by hand, because removal deletes ignored files."
    _inform(rec, title, summary, state_dir)


def worktree_gone(rec: DispatchWorktree, ref: str, git_run: Runner) -> bool:
    """True when a removal that git reported as failed took the tree anyway."""
    if Path(rec.worktree).exists():
        return False
    listed = git_run(["-C", rec.repo, "worktree", "list", "--porcelain", "-z"])
    return listed.returncode == 0 and f"branch {ref}" not in listed.stdout.split("\0")


def removal_refusal(
    rec: DispatchWorktree, ref: str, git_run: Runner, state_dir: Path | None
) -> str:
    """Remove the worktree without force; say why when it stays."""
    why, dropped = scan_ignored(Path(rec.worktree), git_run)
    if why:
        return why
    # A host's showUntrackedFiles setting must not hide a file from git's check.
    show = ["-c", "status.showUntrackedFiles=normal"]
    done = git_run([*show, "-C", rec.repo, "worktree", "remove", rec.worktree])
    if done.returncode != 0 and not worktree_gone(rec, ref, git_run):
        return f"{done.stderr.strip()} (git exit {done.returncode})"
    if dropped:
        title = f"Ignored folders removed with a merged worktree ({rec.dispatch_id})"
        summary = f"`{rec.worktree}` was removed after its merge. It held ignored files in {dropped}, treated as disposable, and they went with it."
        _inform(rec, title, summary, state_dir, work="history")
    return ""
