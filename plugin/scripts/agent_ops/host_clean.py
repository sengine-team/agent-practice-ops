"""Host-scoped cleanup that each machine runs on itself, with no peers or SSH.

It removes this host's own merged offload workspaces and their branches, prunes
stale worktree records and merged leftover ``dispatch/*`` branches in its warm
clones, and closes agentless panes left in a removable or deleted workspace.
It never removes a dirty tree, an unmerged branch, or a tree a process uses.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import cleanup_branches, cleanup_git, cleanup_guard
from agent_ops.host_clean_config import HostCleanConfig as HostCleanConfig
from agent_ops.host_clean_config import HostCleanReport
from agent_ops.host_clean_config import HostCleanRunners as HostCleanRunners
from agent_ops.host_clean_config import default_runners as default_runners
from agent_ops.host_clean_config import is_table as is_table
from agent_ops.host_clean_config import load_config as load_config
from agent_ops.host_clean_git import (
    branch_for,
    clone_of,
    fetch_clones,
    git_out,
    prune_leftovers,
    prune_records,
    remove_workspace,
    workspace_hold,
)
from agent_ops.host_clean_panes import close_panes

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


def _workspaces(roots: Iterable[Path]) -> list[Path]:
    return sorted(
        p
        for root in roots
        if root.is_dir()
        for p in root.iterdir()
        if p.name.startswith("dispatch-") and p.is_dir() and not p.is_symlink()
    )


def _warm_clones(warm: Path | None) -> list[Path]:
    if warm is None or not warm.is_dir():
        return []
    return sorted(p for p in warm.iterdir() if (p / ".git").is_dir())


def _ready_workspaces(
    run: HostCleanRunners,
    owned: dict[Path, Path],
    active_ids: frozenset[str],
    ages: tuple[float, float],
    report: HostCleanReport,
) -> set[Path]:
    ready: set[Path] = set()
    for ws, clone in owned.items():
        why = (
            "active dispatch"
            if branch_for(ws).removeprefix(cleanup_git.DISPATCH_BRANCH) in active_ids
            else workspace_hold(run.git, ws, clone, ages)
        )
        if why:
            report.kept.append(f"{ws}: {why}")
        else:
            ready.add(ws)
    return ready


def _remove_idle(
    run: HostCleanRunners,
    *,
    targets: tuple[dict[Path, Path], set[Path]],
    scope: cleanup_branches.BranchPruneScope,
    ages: tuple[float, float],
    rep: HostCleanReport,
) -> None:
    """Check each removal again under its repository's lock, then prune."""
    ready, clones = targets
    state, lock = scope.state_dir, not rep.dry_run
    if state is None:
        rep.errors.append("no state directory; nothing removed")
        return
    for ws, clone in sorted(ready.items()):
        with cleanup_guard.removal(clone, state, run.git, lock=lock) as kept:
            ident = branch_for(ws).removeprefix(cleanup_git.DISPATCH_BRANCH)
            why = kept.why(ident) or workspace_hold(run.git, ws, clone, ages)
            if not why and cleanup_git.path_busy(ws, run.cwds()):
                why = "in use by a process"
            if why:
                rep.kept.append(f"{ws}: {why}")
            else:
                remove_workspace(run, clone, ws, rep)
    for clone in sorted(clones):
        prune_records(run, clone, rep)
        with cleanup_guard.removal(clone, state, run.git, lock=lock) as kept:
            if kept.refusal:
                rep.kept.append(f"{clone}: {kept.refusal}")
                continue
            active = scope.active_ids | kept.ids
            prune_leftovers(run, clone, rep, replace(scope, active_ids=active))


def run_host_clean(
    cfg: HostCleanConfig,
    run: HostCleanRunners,
    *,
    dry_run: bool = True,
    now: float | None = None,
) -> HostCleanReport:
    """Clean this host's own workspaces, warm clones, and dead panes."""
    rep = HostCleanReport(dry_run=dry_run)
    clones = _warm_clones(cfg.warm_root)
    workspaces = _workspaces(cfg.workspace_roots)
    if not clones and not workspaces:
        close_panes(run, cfg, set(), rep)
        return rep
    scope = cleanup_branches.host_dispatch_scope(run.herdr, apply=not dry_run)
    if scope is None:
        rep.errors.append("dispatch worktree store unreadable")
        return rep
    moment = time.time() if now is None else now
    owned: dict[Path, Path] = {}
    for ws in workspaces:
        clone = clone_of(run.git, ws, cfg.warm_root)
        if clone is None:
            rep.kept.append(f"{ws}: not a worktree of a warm clone")
        else:
            owned[ws] = clone
    branches = {
        c
        for c in clones
        if git_out(run.git, c, "for-each-ref", "--count=1", "refs/heads/dispatch/")
    }
    fetch_clones(run, sorted({*owned.values(), *branches}), rep)
    ready = _ready_workspaces(
        run, owned, scope.active_ids, (moment, cfg.retention_hours), rep
    )
    close_panes(run, cfg, ready, rep)
    ages = (moment, cfg.retention_hours)
    targets = ({ws: owned[ws] for ws in ready}, {*owned.values(), *clones})
    _remove_idle(run, targets=targets, scope=scope, ages=ages, rep=rep)
    return rep
