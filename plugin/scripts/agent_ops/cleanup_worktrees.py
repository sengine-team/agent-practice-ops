"""Guarded reaping of merged, clean, inactive dispatch and run worktrees."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_branches,
    cleanup_git,
    cleanup_guard,
    cleanup_state,
    cleanup_supersession,
    cleanup_worktree_eval,
    dirty_report,
    dispatch_worktree_store,
    host_config,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner


@dataclass(frozen=True)
class WorktreeCleanup:
    """Reaped worktrees, refusals, pruned leftover branches, and dirty items."""

    reaped: tuple[str, ...] = ()
    refused: tuple[str, ...] = ()
    branches_pruned: tuple[str, ...] = ()
    dirty_items: tuple[dirty_report.DirtyItem, ...] = ()
    reaped_dispatch_ids: tuple[str, ...] = ()
    incomplete: bool = False


def _empty_proofs() -> cleanup_supersession.CleanupProofs:
    return cleanup_supersession.CleanupProofs(frozenset(), {}, {})


@dataclass(frozen=True)
class ReapScope:
    """Live activity sets and policy flags for one worktree-reaping sweep."""

    apply: bool = False
    active_ids: frozenset[str] = frozenset()
    live_run_ids: frozenset[str] = frozenset()
    live_cwds: tuple[Path, ...] = ()
    cwd: Path | None = None
    divisions_by_dispatch: Mapping[str, str] | None = None
    pending_integration_ids: frozenset[str] = frozenset()
    dispatch_snapshot_ids: frozenset[str] = frozenset()
    include_runs: bool = True
    prune_branches: bool = True
    proofs: cleanup_supersession.CleanupProofs = field(default_factory=_empty_proofs)
    state_dir: Path | None = None
    now: float | None = None
    allow_force_prune: bool = False
    late_refusal: cleanup_worktree_eval.LateRefusal | None = None


def _reap_repo(
    repo: Path,
    cfg: ReapScope,
    ctx: cleanup_worktree_eval.EvalContext,
    acc: cleanup_worktree_eval.SweepAcc,
) -> bool:
    if not repo.is_dir() or not (repo / ".git").exists():
        return True
    folder = repo / ".worktrees"
    candidates = (
        sorted(
            path
            for path in folder.iterdir()
            if cleanup_branches.classify_worktree(
                path.name, include_runs=cfg.include_runs
            )
        )
        if folder.is_dir()
        else []
    )
    info = cleanup_git.repo_info(
        ctx.git, repo, include_runs=cfg.include_runs, idle_scan=not candidates
    )
    if info is None:
        acc.refused.append(f"{repo.name}: worktree list failed")
        return False
    for worktree in candidates:
        cleanup_worktree_eval.evaluate_worktree(info, worktree, ctx, acc)
    if cfg.apply and info.has_prunable_managed:
        _ = ctx.git(["-C", str(repo), "worktree", "prune"])
    if cfg.prune_branches:
        pruned = cleanup_branches.prune_leftover_branches(
            info,
            ctx.git,
            cleanup_branches.BranchPruneScope(
                apply=cfg.apply,
                active_ids=cfg.active_ids,
                live_run_ids=cfg.live_run_ids,
                include_runs=cfg.include_runs,
                held_keys=cfg.proofs.held_keys,
                superseded_proofs=cfg.proofs.superseded,
                state_dir=cfg.state_dir,
                allow_force_prune=cfg.allow_force_prune,
            ),
        )
        acc.branches_pruned.extend(pruned)
        prefix = f"{repo.name}:{cleanup_git.DISPATCH_BRANCH}"
        acc.reaped_dispatch_ids.extend(
            branch.removeprefix(prefix)
            for branch in pruned
            if branch.startswith(prefix)
        )
    return True


def _reap_members_kept(
    repo: Path,
    cfg: ReapScope,
    ctx: cleanup_worktree_eval.EvalContext,
    acc: cleanup_worktree_eval.SweepAcc,
) -> bool:
    """Reap with pending verification batch members counted as in use."""
    members = cleanup_guard.batch_members(repo, ctx.git)
    if members is None:
        acc.refused.append(f"{repo.name}: batch ledger unreadable")
        return False
    names = cleanup_guard.member_names(members, cfg.state_dir)
    active = cfg.active_ids | names
    pending = cfg.pending_integration_ids | names
    return _reap_repo(
        repo,
        replace(cfg, active_ids=active, pending_integration_ids=pending),
        replace(ctx, active_ids=active, pending_integration_ids=pending),
        acc,
    )


def _reap_repo_guarded(
    repo: Path,
    cfg: ReapScope,
    ctx: cleanup_worktree_eval.EvalContext,
    acc: cleanup_worktree_eval.SweepAcc,
    snapshot: cleanup_state.DispatchSnapshot,
) -> bool:
    state = cfg.state_dir
    if not (repo / ".git").exists():
        return True
    if not cfg.apply or state is None:
        return _reap_members_kept(repo, cfg, ctx, acc)
    try:
        with dispatch_worktree_store.dispatch_lock(repo, state, fail_fast=True):
            tracked = cleanup_state.protected_dispatch_ids(state, snapshot)
            if tracked is None:
                acc.refused.append(f"{repo.name}: store unreadable")
                return False
            # These dispatches were absent when the sweep checked live activity.
            active = cfg.active_ids | (tracked - cfg.dispatch_snapshot_ids)
            start = len(acc.reaped_dispatch_ids)
            ok = _reap_members_kept(
                repo,
                replace(cfg, active_ids=active),
                replace(ctx, active_ids=active),
                acc,
            )
            removed = frozenset(acc.reaped_dispatch_ids[start:])
            cleanup_guard.finish_reaped(removed, repo, state)
            return ok
    except BlockingIOError:
        acc.refused.append(f"{repo.name}: dispatch lock busy")
        return False


def _busy_cwds(cfg: ReapScope) -> tuple[Path, ...] | None:
    """Process, pane and caller cwds; None when processes cannot be read."""
    proc = cleanup_git.proc_cwds()
    cwd = Path.cwd() if cfg.cwd is None else cfg.cwd
    if proc is None:
        return None
    return tuple(dict.fromkeys((*proc, *cfg.live_cwds, cwd.resolve())))


def _undeleted(cwd: Path) -> Path:
    return Path(str(cwd).removesuffix(" (deleted)"))


def live_checker(cfg: ReapScope) -> Callable[[Path, str], bool]:
    """The pass's cwd and run checks, for a worktree that may already be removed."""
    busy = _busy_cwds(cfg)
    cwds = busy and tuple(map(_undeleted, busy))

    def in_use(worktree: Path, branch: str) -> bool:
        return cleanup_git.path_busy(worktree, cwds) or (
            cleanup_branches.matches_live_run((worktree.name, branch), cfg.live_run_ids)
        )

    return in_use


def reap_worktrees(
    repos: tuple[Path, ...], git: Runner, scope: ReapScope | None = None
) -> WorktreeCleanup:
    """Reap clean, merged, inactive dispatch/run worktrees and prune merged branches."""
    cfg = ReapScope() if scope is None else scope
    busy = _busy_cwds(cfg)
    ctx = cleanup_worktree_eval.EvalContext(
        cfg.apply,
        cfg.active_ids,
        cfg.live_run_ids,
        cfg.include_runs,
        cfg.divisions_by_dispatch,
        git,
        busy,
        dirty_report.load_divisions(),
        cfg.pending_integration_ids,
        cfg.proofs,
        cfg.state_dir,
        time.time() if cfg.now is None else cfg.now,
        cfg.allow_force_prune,
        cfg.late_refusal,
    )
    acc = cleanup_worktree_eval.SweepAcc()
    incomplete = busy is None
    snapshot = cleanup_state.DispatchSnapshot()
    for repo in repos:
        if not _reap_repo_guarded(repo, cfg, ctx, acc, snapshot):
            incomplete = True
    return WorktreeCleanup(
        tuple(acc.reaped),
        tuple(acc.refused),
        tuple(acc.branches_pruned),
        tuple(acc.dirty_items),
        tuple(acc.reaped_dispatch_ids),
        incomplete=incomplete,
    )


def report_dirty_worktrees(
    result: WorktreeCleanup,
    *,
    state_dir: Path | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> tuple[dirty_report.DivisionReport, ...]:
    """File deduped per-division blocker briefs for dirty worktrees."""
    if result.incomplete:
        return ()
    return dirty_report.report_dirty_items(
        result.dirty_items,
        scope="worktrees",
        state_dir=state_dir,
        dry_run=dry_run,
        now=now,
    )


def include_host_projects(state: Path, explicit_host: object) -> bool:
    """False when a disposable state dir would otherwise read the live host.toml."""
    if explicit_host is not None:
        return True
    live_cfg = (Path.home() / ".config/agent-practice/host.toml").resolve()
    if host_config.host_config_path().resolve() != live_cfg:
        return True
    live_state = (Path.home() / ".local/state/agent-ops").resolve()
    return state.resolve() == live_state


def reap_dispatch_worktrees(
    repos: tuple[Path, ...],
    *,
    apply: bool,
    active_ids: frozenset[str],
    git: Runner,
    cwd: Path | None = None,
) -> WorktreeCleanup:
    """Compatibility wrapper for reaping dispatch worktrees only."""
    return reap_worktrees(
        repos,
        git,
        ReapScope(apply=apply, active_ids=active_ids, cwd=cwd, include_runs=False),
    )


def refused_reasons_line(refused: Sequence[str]) -> str:
    """Format the top five worktree refusal reasons with counts."""
    if not refused:
        return ""
    counts = Counter(entry.split(": ", 1)[-1] for entry in refused)
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    return "refused: " + ", ".join(f"{count} {reason}" for reason, count in top)
