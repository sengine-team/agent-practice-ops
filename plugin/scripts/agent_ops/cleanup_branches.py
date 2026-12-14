"""Prune leftover merged ``dispatch/*`` and ``run/*`` branches under git-cleanup guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import cleanup_git, cleanup_live, cleanup_state

if TYPE_CHECKING:
    from agent_ops.commands import Runner


@dataclass(frozen=True)
class BranchPruneScope:
    """Policy and active sets for pruning leftover managed branches."""

    apply: bool = False
    active_ids: frozenset[str] = frozenset()
    live_run_ids: frozenset[str] = frozenset()
    include_runs: bool = True


def host_dispatch_scope(herdr: Runner, *, apply: bool) -> BranchPruneScope | None:
    """Protect tracked and live dispatches during per-host branch pruning."""
    state = cleanup_state.cleanup_state_dir()
    tracked = cleanup_state.protected_dispatch_ids(state)
    if tracked is None:
        return None
    live = cleanup_live.live_herdr(herdr, frozenset())
    active_ids = set(tracked)
    if live is not None:
        by_pane, by_agent = cleanup_live.load_dispatch_launches(state)
        active_ids.update(by_pane[pane] for pane in live.pane_ids & by_pane.keys())
        active_ids.update(by_agent[agent] for agent in live.agents & by_agent.keys())
    return BranchPruneScope(
        apply=apply, active_ids=frozenset(active_ids), include_runs=False
    )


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
    return cleanup_git.is_merged(git, info.repo, branch, info.base, *info.extra_bases)


def prune_leftover_branches(
    info: cleanup_git.RepoInfo,
    git: Runner,
    scope: BranchPruneScope,
    *,
    errors: list[str] | None = None,
) -> tuple[str, ...]:
    """Delete merged leftover ``dispatch/*`` and ``run/*`` branches without worktrees."""
    if info.base is None:
        return ()
    refs = ["refs/heads/dispatch", *(["refs/heads/run"] if scope.include_runs else [])]
    listed = git(
        ["-C", str(info.repo), "for-each-ref", "--format=%(refname:short)", *refs]
    )
    if listed.returncode != 0:
        if errors is not None:
            errors.append(f"{info.repo}: could not list managed branches")
        return ()
    pruned: list[str] = []
    for raw in listed.stdout.splitlines():
        branch = raw.strip()
        if not _should_prune(branch, info, scope, git):
            continue
        if not scope.apply or cleanup_git.delete_merged_branch(git, info, branch):
            pruned.append(f"{info.repo.name}:{branch}")
        elif errors is not None:
            errors.append(f"{info.repo}: could not delete {branch}")
    return tuple(pruned)
