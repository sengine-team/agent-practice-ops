"""Preserve failed dispatches and clean up successful integration worktrees."""

from __future__ import annotations

import os
import stat
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, token_usage, verification_gates
from agent_ops import dispatch_worktree_store as _store
from agent_ops.dispatch_merge_readiness import ignored_refusal
from agent_ops.dispatch_worktree_plan import plan_claims
from agent_ops.dispatch_worktree_readiness import (
    is_tracked_clean,
    report_kept_worktree,
    worktree_gone,
)
from agent_ops.dispatch_worktree_run import is_completed_run
from agent_ops.dispatch_worktree_target import push_landed_target

if TYPE_CHECKING:
    from collections.abc import Collection

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult
    from agent_ops.git_merge_diagnostics import MergeFailure


def resolve_batch_blockers(
    brief_ids: Collection[str], state_dir: Path | None = None
) -> int:
    """Resolve open blocker briefs recorded for a verification batch."""
    targets = set(filter(None, brief_ids))
    resolved = 0
    for item in briefs.list_briefs(state_dir=state_dir):
        if (
            item.id in targets
            and item.severity == "blocker"
            and briefs.resolve_brief(item.id, state_dir=state_dir) is not None
        ):
            resolved += 1
    return resolved


def push_target(
    rec: DispatchWorktree,
    target: str | tuple[str, str],
    git_run: Runner,
    state_dir: Path | None,
) -> IntegrateResult:
    ok, detail, brief_id = push_landed_target(rec, target, git_run, state_dir=state_dir)
    return (
        rec.result("merged") if ok else rec.result("merged", detail, brief_id=brief_id)
    )


def _unreadable(vanished: list[OSError], error: OSError) -> None:
    if not isinstance(error, FileNotFoundError):
        raise error
    vanished.append(error)


def _marks_repo(entry: Path) -> bool:
    """False for no ``.git`` or the empty marker file that uv writes."""
    try:
        info = entry.lstat()
    except FileNotFoundError:
        return False
    return not (stat.S_ISREG(info.st_mode) and info.st_size == 0)


def holds_nested_repo(tree: Path) -> bool:
    """True when a folder below ``tree`` has its own ``.git``, or cannot be read.

    Git archives such a folder as a bare commit pointer, and removal deletes its
    files and history. This covers nested clones, ignored or not, and submodules.
    An empty ``.git`` file names no repository and does not count.
    """
    try:
        # A folder that vanished may have moved, so walk once more.
        for _ in range(2):
            vanished = list[OSError]()
            found = any(
                _marks_repo(Path(root) / ".git")
                for root, _, _ in os.walk(tree, onerror=partial(_unreadable, vanished))
                if Path(root) != tree
            )
            if found or not vanished:
                return found
    except OSError:
        return True
    return True


def keeps_nested_tree(rec: DispatchWorktree, state_dir: Path | None) -> bool:
    """True when the finished tree must stay for a nested repository; report once."""
    tree = Path(rec.worktree)
    if not (tree.is_dir() and holds_nested_repo(tree)):
        return False
    title = f"Worktree kept for a nested repository ({rec.dispatch_id})"
    filed = briefs.list_briefs(
        include_resolved=True, include_archived=True, state_dir=state_dir
    )
    if not any(item.title == title for item in filed):
        summary = f"Dispatch {rec.dispatch_id} is merged, but `{tree}` holds a nested repository, or a folder that cannot be read. Its worktree and branch are kept. Move that work out, then remove them."
        item = briefs.BriefInput(
            rec.division,
            title,
            summary,
            "info",
            Path(rec.repo).name,
            rec.dispatch_id,
        )
        # The record is already merged, so no later pass would file this again.
        _ = briefs.file_or_escalate(
            rec.division,
            title,
            lambda: briefs.add_brief(item, state_dir=state_dir),
            summary,
        )
    return True


def removal_refusal(rec: DispatchWorktree, ref: str, git_run: Runner) -> str:
    """Remove the worktree without force; say why when it stays."""
    if why := ignored_refusal(rec, git_run):
        return why
    done = git_run(["-C", rec.repo, "worktree", "remove", rec.worktree])
    if done.returncode == 0:
        return ""
    why = f"{done.stderr.strip()} (git exit {done.returncode})"
    return "" if worktree_gone(rec, ref, git_run) else why


def _landing_merge(rec: DispatchWorktree, oid: str, head: str, git_run: Runner) -> str:
    """The merge on ``head`` that brought in the dispatch's own work, if any."""
    listed = git_run(
        [
            "-C",
            rec.repo,
            "rev-list",
            "--first-parent",
            "--merges",
            "--parents",
            f"{oid}..{head}",
        ]
    )
    for line in listed.stdout.splitlines():
        merge, first, *others = line.split()
        if oid not in others:
            continue
        own = git_run(
            ["-C", rec.repo, "rev-list", "--no-merges", "-n", "1", f"{first}..{oid}"]
        )
        return merge if own.stdout.strip() else ""
    return ""


def finalize_clean_merge(
    rec: DispatchWorktree,
    oid: str,
    git_run: Runner,
    state_dir: Path | None,
    *,
    landed: str = "",
) -> IntegrateResult:
    if is_completed_run(rec):
        _store.finish_records(rec.dispatch_id, "merged", state_dir)
        return rec.result("merged")
    landed = _landing_merge(rec, oid, landed or "HEAD", git_run)
    if landed and (claims := plan_claims(rec)):
        _ = verification_gates.record_landed_links(
            Path(rec.repo), landed, claims, rec.dispatch_id, "integrator"
        )
    _store.finish_records(rec.dispatch_id, "merged", state_dir, landed=landed)
    ref = f"refs/heads/{rec.branch}"
    if not keeps_nested_tree(rec, state_dir):
        if why := removal_refusal(rec, ref, git_run):
            report_kept_worktree(rec, oid, why, state_dir)
        else:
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
    if pending.returncode == 1 and is_tracked_clean(Path(rec.repo), git_run):
        return "Main checkout left clean."
    return f"Main checkout cleanup could not be verified. {aborted.stderr.strip()}"


def escalate_failure(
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
