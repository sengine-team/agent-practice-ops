"""Prune leftover merged ``dispatch/*`` and ``run/*`` branches under git-cleanup guards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_ops import cleanup_git, cleanup_live, cleanup_prune, cleanup_state

if TYPE_CHECKING:
    from agent_ops.commands import Runner

Kind = Literal["dispatch", "run"]


@dataclass(frozen=True)
class BranchPruneScope:
    """Policy and active sets for pruning leftover managed branches."""

    apply: bool = False
    active_ids: frozenset[str] = frozenset()
    live_run_ids: frozenset[str] = frozenset()
    include_runs: bool = True
    held_keys: frozenset[str] = frozenset()
    superseded_merged_ids: frozenset[str] = frozenset()
    allow_force_prune: bool = False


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


def matches_live_run(names: tuple[str, ...], live_run_ids: frozenset[str]) -> bool:
    """True when a ``run-<id>-...`` folder or ``run/<id>/...`` branch is live."""
    prefixes = tuple(f"{cleanup_git.RUN_PREFIX}{rid}-" for rid in live_run_ids)
    return any(f"{n.replace('/', '-')}-".startswith(prefixes) for n in names)


def classify_worktree(name: str, *, include_runs: bool) -> tuple[Kind, str, str] | None:
    """Classify a managed ``.worktrees/`` folder into ``(kind, ident, branch_prefix)``."""
    if name.startswith(cleanup_git.DISPATCH_PREFIX):
        return (
            "dispatch",
            name.removeprefix(cleanup_git.DISPATCH_PREFIX),
            cleanup_git.DISPATCH_BRANCH,
        )
    if include_runs and name.startswith(cleanup_git.RUN_PREFIX):
        return "run", name, cleanup_git.RUN_BRANCH
    return None


def _branch_matches_live_run(branch: str, live_run_ids: frozenset[str]) -> bool:
    suffix = branch.removeprefix(cleanup_git.RUN_BRANCH)
    return any(suffix == rid or suffix.startswith(f"{rid}/") for rid in live_run_ids)


def _is_protected(
    branch: str, info: cleanup_git.RepoInfo, scope: BranchPruneScope
) -> bool:
    allowed = (cleanup_git.DISPATCH_BRANCH, cleanup_git.RUN_BRANCH)
    if (
        not branch.startswith(allowed)
        or not info.base
        or branch in info.checked_out
        or branch in {info.base, info.current_branch}
    ):
        return True
    if branch.startswith(cleanup_git.DISPATCH_BRANCH):
        return branch.removeprefix(cleanup_git.DISPATCH_BRANCH) in scope.active_ids
    return not scope.include_runs or _branch_matches_live_run(
        branch, scope.live_run_ids
    )


def _can_force_prune(
    branch: str, info: cleanup_git.RepoInfo, scope: BranchPruneScope, git: Runner
) -> bool:
    if (
        not scope.allow_force_prune
        or info.base is None
        or not branch.startswith(cleanup_git.DISPATCH_BRANCH)
    ):
        return False
    did = branch.removeprefix(cleanup_git.DISPATCH_BRANCH)
    if did in scope.held_keys or branch in scope.held_keys:
        return False
    return did in scope.superseded_merged_ids or cleanup_prune.is_patch_id_landed(
        git, info.repo, branch, info.base
    )


def _prune_mode(
    branch: str, info: cleanup_git.RepoInfo, scope: BranchPruneScope, git: Runner
) -> tuple[bool, bool]:
    if _is_protected(branch, info, scope) or info.base is None:
        return False, False
    if cleanup_git.is_merged(git, info.repo, branch, info.base, *info.extra_bases):
        return True, False
    force = _can_force_prune(branch, info, scope, git)
    return force, force


def prune_leftover_branches(
    info: cleanup_git.RepoInfo,
    git: Runner,
    scope: BranchPruneScope,
    *,
    errors: list[str] | None = None,
) -> tuple[str, ...]:
    """Delete merged, superseded-merged, or patch-id-landed leftover managed branches."""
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
        prune, force = _prune_mode(branch, info, scope, git)
        if not prune:
            continue
        if not scope.apply or cleanup_git.delete_merged_branch(
            git, info, branch, force=force
        ):
            pruned.append(f"{info.repo.name}:{branch}")
        elif errors is not None:
            errors.append(f"{info.repo}: could not delete {branch}")
    return tuple(pruned)
