"""Per-worktree safety checks and dirty/unmerged classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_branches,
    cleanup_git,
    cleanup_prune,
    cleanup_recheck,
    cleanup_supersession,
    dirty_report,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dirty_report import DivisionMap

Kind = cleanup_branches.Kind


def _empty_proofs() -> cleanup_supersession.CleanupProofs:
    return cleanup_supersession.CleanupProofs(frozenset(), {}, {})


@dataclass(frozen=True)
class EvalContext:
    """Shared read-only state for evaluating worktree candidates."""

    apply: bool
    active_ids: frozenset[str]
    live_run_ids: frozenset[str]
    include_runs: bool
    divisions_by_dispatch: Mapping[str, str] | None
    git: Runner
    busy_cwds: tuple[Path, ...] | None
    divs: DivisionMap
    pending_integration_ids: frozenset[str] = frozenset()
    proofs: cleanup_supersession.CleanupProofs = field(default_factory=_empty_proofs)
    state_dir: Path | None = None
    now: float = 0.0
    allow_force_prune: bool = False


@dataclass(frozen=True)
class _ReapTarget:
    sub: cleanup_prune.WorktreeSubject
    force_wt: bool
    force_br: bool
    decision: cleanup_prune.ReapDecision


@dataclass
class SweepAcc:
    """Mutable tally gathered across repositories during one sweep."""

    reaped: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    branches_pruned: list[str] = field(default_factory=list)
    dirty_items: list[dirty_report.DirtyItem] = field(default_factory=list)
    reaped_dispatch_ids: list[str] = field(default_factory=list)


def _is_active(ident: str, worktree: Path, branch: str, ctx: EvalContext) -> bool:
    names = (worktree.name, branch)
    busy = cleanup_git.path_busy(worktree, ctx.busy_cwds)
    return (
        busy
        or ident in ctx.active_ids
        or cleanup_branches.matches_live_run(names, ctx.live_run_ids)
    )


def _branch_refusal(
    info: cleanup_git.RepoInfo,
    worktree: Path,
    spec: tuple[Kind, str, str],
    ctx: EvalContext,
) -> tuple[str | None, str, bool, str]:
    kind, ident, expected_prefix = spec
    meta = info.worktrees.get(worktree.resolve())
    branch = (
        meta.branch
        if meta and not meta.detached and meta.branch
        else cleanup_git.branch_name(ctx.git, worktree)
    )
    reason: str | None = None
    unmerged, tip = False, ""
    if (meta is not None and meta.detached) or branch == "HEAD":
        reason = f"{ident}: detached HEAD"
    elif (
        branch != f"{expected_prefix}{ident}"
        if kind == "dispatch"
        else not branch.startswith(expected_prefix)
    ):
        reason = f"{ident}: not a {kind} branch"
    elif info.base is None:
        reason = f"{ident}: no integration branch"
    elif branch in {info.base, info.current_branch}:
        reason = f"{ident}: protected branch"
    elif not (
        tip := cleanup_recheck.verified_worktree_tip(
            ctx.git, info.repo, worktree, branch
        )
    ):
        reason = f"{ident}: tip mismatch"
    elif not cleanup_git.is_ancestor(ctx.git, info.repo, tip, (info.base,)):
        reason, unmerged = f"{ident}: unmerged", True
    return reason, branch, unmerged, tip


def _div_hint(kind: Kind, ident: str, ctx: EvalContext) -> str:
    divs = ctx.divisions_by_dispatch
    return divs.get(ident, "") if kind == "dispatch" and divs else ""


def _do_reap(
    info: cleanup_git.RepoInfo, target: _ReapTarget, ctx: EvalContext, acc: SweepAcc
) -> None:
    sub = target.sub
    if ctx.apply:
        if refusal := cleanup_prune.pre_delete_refusal(
            ctx.git, ctx.state_dir, sub, target.decision
        ):
            acc.refused.append(refusal)
            return
        allow = cleanup_recheck.branch_hold_checker(ctx.state_dir, sub, target.decision)
        guard = cleanup_git.BranchDeleteGuard(
            target.force_wt, target.force_br, sub.tip, allow
        )
        if not cleanup_git.remove_worktree_and_branch(
            ctx.git, info, sub.worktree, sub.branch, guard=guard
        ):
            acc.refused.append(cleanup_recheck.remove_failure_reason(sub, allow))
            return
    acc.reaped.append(sub.ident)
    if sub.kind == "dispatch":
        acc.reaped_dispatch_ids.append(sub.ident)


def _handle_clean(
    info: cleanup_git.RepoInfo,
    worktree: Path,
    spec: tuple[Kind, str, str],
    ctx: EvalContext,
    acc: SweepAcc,
) -> None:
    kind, ident, _prefix = spec
    refusal, branch, is_unmerged, tip = _branch_refusal(info, worktree, spec, ctx)
    sub = cleanup_prune.WorktreeSubject(
        info.repo, worktree, kind, ident, branch, info.base, tip
    )
    final_refusal, force_br, dec = cleanup_prune.clean_reap_plan(
        ctx.git, sub, (refusal, is_unmerged, ctx.allow_force_prune), ctx.proofs
    )
    if final_refusal is None:
        _do_reap(info, _ReapTarget(sub, False, force_br, dec), ctx, acc)
        return
    acc.refused.append(final_refusal)
    if is_unmerged and not (
        kind == "dispatch" and ident in ctx.pending_integration_ids
    ):
        hints = dirty_report.InspectHints(
            repo=info.repo,
            branch=branch,
            base=info.base,
            division=_div_hint(kind, ident, ctx),
            status_text="",
            loaded_divisions=ctx.divs,
        )
        acc.dirty_items.append(
            dirty_report.inspect_dirty_path(ctx.git, worktree, hints)
        )


def _handle_dirty(
    info: cleanup_git.RepoInfo,
    worktree: Path,
    spec: tuple[Kind, str, str],
    ctx: EvalContext,
    acc: SweepAcc,
) -> bool:
    kind, ident, _prefix = spec
    status = ctx.git(
        ["--no-optional-locks", "-C", str(worktree), "status", "--porcelain"]
    )
    ok = status.returncode == 0
    if ok and not status.stdout.strip():
        return False
    if ok and ctx.allow_force_prune:
        refusal, branch, is_unmerged, tip = _branch_refusal(info, worktree, spec, ctx)
        sub = cleanup_prune.WorktreeSubject(
            info.repo, worktree, kind, ident, branch, info.base, tip
        )
        dec = cleanup_prune.can_auto_reap_dirty(
            ctx.git, sub, (refusal is None, is_unmerged), ctx.proofs, ctx.now
        )
        if dec.allowed:
            _do_reap(info, _ReapTarget(sub, True, is_unmerged, dec), ctx, acc)
            return True
    acc.refused.append(f"{ident}: dirty")
    hints = dirty_report.InspectHints(
        repo=info.repo,
        base=info.base,
        division=_div_hint(kind, ident, ctx),
        status_text=status.stdout if ok else None,
        loaded_divisions=ctx.divs,
    )
    acc.dirty_items.append(dirty_report.inspect_dirty_path(ctx.git, worktree, hints))
    return True


def evaluate_worktree(
    info: cleanup_git.RepoInfo, worktree: Path, ctx: EvalContext, acc: SweepAcc
) -> None:
    """Reap or refuse one managed worktree directory under git-cleanup guards."""
    invalid = (
        not worktree.is_dir()
        or worktree.is_symlink()
        or worktree.resolve() == info.repo.resolve()
    )
    spec = (
        None
        if invalid
        else cleanup_branches.classify_worktree(
            worktree.name, include_runs=ctx.include_runs
        )
    )
    if spec is None:
        return
    kind, ident, _prefix = spec
    meta = info.worktrees.get(worktree.resolve())
    held = ctx.proofs.held_keys
    if _is_active(ident, worktree, "" if meta is None else meta.branch, ctx):
        acc.refused.append(f"{ident}: active")
    elif meta is None:
        acc.refused.append(f"{ident}: not a git worktree")
    elif meta.locked:
        acc.refused.append(f"{ident}: locked")
    elif meta.branch in held or (kind == "dispatch" and ident in held):
        acc.refused.append(f"{ident}: merge hold")
    elif not _handle_dirty(info, worktree, spec, ctx, acc):
        _handle_clean(info, worktree, spec, ctx, acc)
