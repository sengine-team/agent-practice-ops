"""Run and record the full check of a clean HEAD, as the installer requires."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_worktree_finish,
    paths,
    verification_batch,
    verification_batch_checks,
    verification_push,
)
from agent_ops.commands import make_runner
from agent_ops.verification_release import require_full

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

_DIFF_OPTIONS = (
    ("base", "--base"),
    ("candidate", "--candidate"),
    ("target", "--target"),
    ("run", "--run"),
    ("json_out", "--json"),
)


def _rejects_options(args: argparse.Namespace) -> bool:
    """Report diff-recipe options, which ``--full`` would otherwise ignore."""
    given = [
        flag
        for name, flag in _DIFF_OPTIONS
        if getattr(args, name, None) not in (None, False)
    ]
    if given:
        print(
            f"agent-ops verify: --full cannot be used with {', '.join(given)}",
            file=sys.stderr,
        )
    return bool(given)


def cmd_full(args: argparse.Namespace, repo: Path) -> int:
    """Refuse diff options, then run the monitored full check."""
    if _rejects_options(args):
        return 2
    from agent_ops import build_monitor, dispatch_worktree_store

    with build_monitor.observe_verification(
        repo, paths.state_dir(), dispatch_worktree_store.build_lifecycle
    ):
        return _run_full(repo)


def _run_full(repo: Path) -> int:
    """Return 0 on a recorded pass, 1 on a failed check, 2 when it cannot count."""
    git = make_runner("git")
    try:
        head = git(["-C", str(repo), "rev-parse", "--verify", "HEAD"])
        status = git(
            ["-C", str(repo), "status", "--porcelain", "--untracked-files=normal"]
        )
        if head.returncode or status.returncode:
            raise ValueError(f"cannot read the checkout at {repo}")
        if status.stdout.strip():
            raise ValueError("the tree is not clean; commit or remove every change")
        batch = verification_batch.tracked_batch(repo, "master", git)
        if batch is None:
            raise ValueError("cannot resolve repository verification state")
        commit = head.stdout.strip()
        with batch.lease():
            pending = batch.pending()
            if pending and not (
                commit == batch.tip()
                and verification_batch.superseded_by_head(batch, pending, commit)
            ):
                raise ValueError("a verification batch is pending on master")
            result = verification_batch_checks.verify(batch, commit, fresh=True)
        verdict = "passed" if result.passed else "failed"
        print(f"Full verification {verdict} for {commit}\nLog: {result.log}")
        if not result.passed:
            return 1
        # A repository may also require this check from other hosts.
        _ = require_full(repo, commit, git)
    except BlockingIOError:
        print("agent-ops verify: another integration owns master", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"agent-ops verify: {exc}", file=sys.stderr)
        return 2
    return 0


def _push_commit_clearable(
    batch: verification_batch.Batch, head: str, commit: str, remote: str
) -> bool:
    return (
        batch.run("merge-base", "--is-ancestor", commit, head)[0] != 0
        or verification_push.verify_on_origin(
            batch.repo, batch.target, commit, batch.git, remote=remote
        ).on_origin
    )


def _cleanup_cleared_batch(
    batch: verification_batch.Batch,
    head: str,
    commits: set[str],
    brief_ids: set[str],
    push_briefs: dict[str, set[str]],
) -> None:
    state_dir = paths.state_dir()
    norm = str(batch.repo.resolve())
    for hold in verification_push.all_holds(state_dir=state_dir):
        if (
            (hold.repo, hold.target) == (norm, batch.target)
            and hold.commit in commits
            and _push_commit_clearable(batch, head, hold.commit, hold.remote)
            and verification_push.clear_push_hold(
                batch.repo,
                batch.target,
                remote=hold.remote,
                expected=hold,
                state_dir=state_dir,
            )
            and hold.brief_id
        ):
            brief_ids.add(hold.brief_id)
    for commit, ids in push_briefs.items():
        if _push_commit_clearable(batch, head, commit, "origin"):
            brief_ids.update(ids)
    _ = dispatch_worktree_finish.resolve_batch_blockers(brief_ids, state_dir=state_dir)


def cmd_clear_stale_batch(repo: Path) -> int:
    """Safely archive and clear an orphaned or superseded pending verification batch."""
    git = make_runner("git")
    try:
        status = git(
            ["-C", str(repo), "status", "--porcelain", "--untracked-files=normal"]
        )
        if status.returncode:
            raise ValueError(f"cannot read the checkout at {repo}")
        if status.stdout.strip():
            raise ValueError("the tree is not clean; commit or remove every change")
        batch = verification_batch.tracked_batch(repo, "master", git)
        if batch is None:
            raise ValueError("cannot resolve repository verification state")
        with batch.lease():
            members = batch.pending()
            if not members:
                raise ValueError("no pending verification batch on master")
            head = batch.tip()
            head_res = batch.result(head)
            head_verified = head_res is not None and head_res.passed
            for member in members:
                commit = member.merge or member.candidate
                if batch.run("merge-base", "--is-ancestor", commit, head)[0] == 0 and (
                    not head_verified or commit == head
                ):
                    raise ValueError(
                        f"batch commit {commit[:12]} is an ancestor of {batch.target} "
                        f"HEAD {head[:12]}; refusing to clear"
                    )
            commits, brief_ids, push_briefs = verification_batch.stale_cleanup_targets(
                batch, members
            )
            _ = verification_push.all_holds(state_dir=paths.state_dir())
            archive_path = verification_batch.archive_stale(batch, head, members)
            _cleanup_cleared_batch(batch, head, commits, brief_ids, push_briefs)
        print(
            f"Cleared stale verification batch on {batch.target} "
            f"({len(members)} member(s)); archived to {archive_path}"
        )
    except BlockingIOError:
        print(
            "agent-ops verify-batch: another integration owns master", file=sys.stderr
        )
        return 2
    except (OSError, ValueError) as exc:
        print(f"agent-ops verify-batch: {exc}", file=sys.stderr)
        return 2
    return 0
