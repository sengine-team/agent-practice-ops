"""Dry-run merge of a worktree HEAD against the integration branch."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.prebrief_repo import git_result, git_stdout

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.prebrief_repo import CommandRunner

_MERGE_TREE = (
    "merge-tree",
    "--write-tree",
    "--name-only",
    "-z",
    "--no-messages",
)
_LOCAL_BRANCHES = ("master", "main")


def _local_branch(root: Path, run: CommandRunner, name: str) -> str | None:
    ref = f"refs/heads/{name}"
    if git_stdout(root, ("rev-parse", "--verify", "--quiet", ref), run):
        return name
    return None


def _integration_ref(root: Path, run: CommandRunner) -> str | None:
    configured = git_stdout(
        root, ("config", "--local", "--get", "agent-ops.integrationBranch"), run
    )
    branch = configured.strip() if configured else ""
    if branch and git_stdout(root, ("rev-parse", "--verify", "--quiet", branch), run):
        return branch
    for name in _LOCAL_BRANCHES:
        if found := _local_branch(root, run, name):
            return found
    return None


def merge_conflicts(root: Path, run: CommandRunner) -> tuple[str, ...] | None:
    """Paths that would conflict merging HEAD into the integration branch.

    Empty when the merge is clean. None when Git cannot say.
    """
    ref = _integration_ref(root, run)
    if ref is None:
        return None
    head = git_stdout(root, ("rev-parse", "HEAD"), run)
    tip = git_stdout(root, ("rev-parse", ref), run)
    if not head or not tip:
        return None
    if head.strip() == tip.strip():
        return ()
    result = git_result(root, (*_MERGE_TREE, ref, "HEAD"), run)
    if result.timed_out or result.returncode not in (0, 1):
        return None
    if result.returncode == 0:
        return ()
    names = tuple(sorted({name for name in result.stdout.split("\0")[1:] if name}))
    return names or None
