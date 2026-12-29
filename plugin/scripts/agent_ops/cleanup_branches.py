"""Prune leftover merged ``dispatch/*`` and ``run/*`` branches under git-cleanup guards."""

from __future__ import annotations

import functools
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent_ops import (
    cleanup_git,
    cleanup_live,
    cleanup_prune,
    cleanup_recheck,
    cleanup_state,
    cleanup_supersession,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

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
    superseded_proofs: Mapping[str, cleanup_supersession.SupersessionProof] = field(
        default_factory=dict[str, cleanup_supersession.SupersessionProof]
    )
    state_dir: Path | None = None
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
        apply=apply,
        active_ids=frozenset(active_ids),
        include_runs=False,
        state_dir=state,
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


def _is_protected(
    branch: str, info: cleanup_git.RepoInfo, scope: BranchPruneScope
) -> bool:
    allowed = (cleanup_git.DISPATCH_BRANCH, cleanup_git.RUN_BRANCH)
    if (
        not branch.startswith(allowed)
        or not info.base
        or branch in info.checked_out
        or branch in {info.base, info.current_branch}
        or branch in scope.active_ids
    ):
        return True
    if branch.startswith(cleanup_git.DISPATCH_BRANCH):
        return branch.removeprefix(cleanup_git.DISPATCH_BRANCH) in scope.active_ids
    suffix = branch.removeprefix(cleanup_git.RUN_BRANCH)
    return not scope.include_runs or any(
        suffix == rid or suffix.startswith(f"{rid}/") for rid in scope.live_run_ids
    )


def _branch_did(branch: str) -> str:
    return (
        branch.removeprefix(cleanup_git.DISPATCH_BRANCH)
        if branch.startswith(cleanup_git.DISPATCH_BRANCH)
        else ""
    )


def _prune_plan(
    branch: str, info: cleanup_git.RepoInfo, scope: BranchPruneScope, git: Runner
) -> tuple[bool, bool, str, str, frozenset[str]]:
    empty: tuple[bool, bool, str, str, frozenset[str]] = (
        False,
        False,
        "",
        "",
        frozenset(),
    )
    if _is_protected(branch, info, scope) or info.base is None:
        return empty
    tip, did = (
        cleanup_git.rev_oid(git, info.repo, f"refs/heads/{branch}"),
        _branch_did(branch),
    )
    if not tip or did in scope.held_keys or branch in scope.held_keys:
        return empty
    if cleanup_git.is_ancestor(git, info.repo, tip, (info.base, *info.extra_bases)):
        ok, sup_tip, h_ids = cleanup_recheck.merged_branch_hold_guard(
            info.repo, branch, did, tip, scope.superseded_proofs
        )
        return (True, False, tip, sup_tip, h_ids) if ok else empty
    if not (scope.allow_force_prune and did):
        return empty
    sup_ok, sup_tip, h_ids = cleanup_recheck.branch_force_decision(
        info.repo, branch, did, tip, scope.superseded_proofs
    )
    if sup_ok:
        return True, True, tip, sup_tip, h_ids
    landed = cleanup_prune.is_patch_id_landed(git, info.repo, tip, info.base)
    return (True, True, tip, "", frozenset()) if landed else empty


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
        prune, force, tip, sup_tip, h_ids = _prune_plan(branch, info, scope, git)
        if not prune:
            continue
        guard = cleanup_git.BranchDeleteGuard(
            force_branch=force,
            expected_oid=tip,
            allow_branch_delete=functools.partial(
                cleanup_supersession.holds_still_allow,
                scope.state_dir,
                _branch_did(branch),
                branch,
                superseded_tip=sup_tip,
                allowed_hold_ids=h_ids,
            ),
        )
        ok = not scope.apply or cleanup_git.delete_merged_branch(
            git, info, branch, guard=guard
        )
        if ok:
            pruned.append(f"{info.repo.name}:{branch}")
        elif errors is not None:
            errors.append(f"{info.repo}: could not delete {branch}")
    return tuple(pruned)


def scan_ignored(worktree: Path, git: Runner) -> tuple[str, str]:
    """Why removing ``worktree`` would lose an ignored file, and what it drops."""
    from agent_ops import dispatch_worktree_finish

    return dispatch_worktree_finish.scan_ignored(worktree, git)
