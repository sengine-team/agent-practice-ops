"""Run and record the full check of a clean HEAD, as the installer requires."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from agent_ops import verification_batch, verification_batch_checks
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
    from agent_ops import build_monitor, dispatch_worktree_store, paths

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
            if batch.pending():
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


def cmd_clear_stale_batch(repo: Path) -> int:
    """Safely archive and clear an orphaned pending verification batch."""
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
            for member in members:
                commit = member.merge or member.candidate
                code, _ = batch.run("merge-base", "--is-ancestor", commit, head)
                if code == 0:
                    raise ValueError(
                        f"batch commit {commit[:12]} is an ancestor of {batch.target} "
                        f"HEAD {head[:12]}; refusing to clear"
                    )
            archive_path = verification_batch.archive_stale(batch, head, members)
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
