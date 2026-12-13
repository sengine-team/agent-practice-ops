"""Prune leftover merged ``dispatch/*`` and ``run/*`` branches under git-cleanup guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import cleanup_git

if TYPE_CHECKING:
    from agent_ops.commands import Runner


@dataclass(frozen=True)
class BranchPruneScope:
    """Policy and active sets for pruning leftover managed branches."""

    apply: bool = False
    active_ids: frozenset[str] = frozenset()
    live_run_ids: frozenset[str] = frozenset()
    include_runs: bool = True


def _branch_matches_live_run(branch: str, live_run_ids: frozenset[str]) -> bool:
    suffix = branch.removeprefix(cleanup_git.RUN_BRANCH)
    return any(suffix == rid or suffix.startswith(f"{rid}/") for rid in live_run_ids)


def _should_prune(
    branch: str, info: cleanup_git.RepoInfo, scope: BranchPruneScope, git: Runner
) -> bool:
    allowed = (cleanup_git.DISPATCH_BRANCH, cleanup_git.RUN_BRANCH)
    if not branch.startswith(allowed) or not info.base or branch in info.checked_out:
        return False
    if branch in {info.base, info.current_branch}:
        return False
    if branch.startswith(cleanup_git.DISPATCH_BRANCH) and (
        branch.removeprefix(cleanup_git.DISPATCH_BRANCH) in scope.active_ids
    ):
        return False
    if branch.startswith(cleanup_git.RUN_BRANCH) and (
        not scope.include_runs or _branch_matches_live_run(branch, scope.live_run_ids)
    ):
        return False
    return cleanup_git.is_merged(git, info.repo, branch, info.base)


def prune_leftover_branches(
    info: cleanup_git.RepoInfo, git: Runner, scope: BranchPruneScope
) -> tuple[str, ...]:
    """Delete merged leftover ``dispatch/*`` and ``run/*`` branches without worktrees."""
    if info.base is None:
        return ()
    refs = ["refs/heads/dispatch", *(["refs/heads/run"] if scope.include_runs else [])]
    listed = git(
        ["-C", str(info.repo), "for-each-ref", "--format=%(refname:short)", *refs]
    )
    if listed.returncode != 0:
        return ()
    pruned: list[str] = []
    for raw in listed.stdout.splitlines():
        branch = raw.strip()
        if not _should_prune(branch, info, scope, git):
            continue
        if not scope.apply or cleanup_git.delete_merged_branch(git, info, branch):
            pruned.append(f"{info.repo.name}:{branch}")
    return tuple(pruned)
