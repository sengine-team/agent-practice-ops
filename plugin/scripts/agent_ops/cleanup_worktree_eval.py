"""Per-worktree safety checks and dirty/unmerged classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_branches,
    cleanup_git,
    cleanup_prune,
    cleanup_recheck,
    dirty_report,
)

if TYPE_CHECKING:
    from pathlib import Path


from agent_ops.cleanup_branch_checks import EvalContext as EvalContext
from agent_ops.cleanup_branch_checks import Kind as Kind
from agent_ops.cleanup_branch_checks import LateRefusal as LateRefusal
from agent_ops.cleanup_branch_checks import branch_refusal as _branch_refusal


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
    from agent_ops import merge_holds

    if merge_holds.fenced(ident):
        return True
    names = (worktree.name, branch)
    busy = cleanup_git.path_busy(worktree, ctx.busy_cwds)
    return (
        busy
        or not ctx.active_ids.isdisjoint((ident, branch))
        or cleanup_branches.matches_live_run(names, ctx.live_run_ids)
    )


def _div_hint(kind: Kind, ident: str, ctx: EvalContext) -> str:
    divs = ctx.divisions_by_dispatch
    return divs.get(ident, "") if kind == "dispatch" and divs else ""


def _late_refusal(sub: cleanup_prune.WorktreeSubject, ctx: EvalContext) -> str:
    """Ask again whether a brief, pane or agent now needs the tree."""
    if ctx.late_refusal is None:
        return ""
    why = ctx.late_refusal(sub.ident, sub.worktree, sub.branch)
    return f"{sub.ident}: {why}" if why else ""


def _do_reap(
    info: cleanup_git.RepoInfo, target: _ReapTarget, ctx: EvalContext, acc: SweepAcc
) -> None:
    sub = target.sub
    if cleanup_git.holds_nested_repo(sub.worktree):
        acc.refused.append(f"{sub.ident}: holds a nested repository")
        return
    from agent_ops import dispatch_worktree_finish

    why, dropped = dispatch_worktree_finish.scan_ignored(sub.worktree, ctx.git)
    if why:
        acc.refused.append(f"{sub.ident}: {why}")
        return
    if ctx.apply:
        if refusal := cleanup_prune.pre_delete_refusal(
            ctx.git, ctx.state_dir, sub, target.decision
        ) or _late_refusal(sub, ctx):
            acc.refused.append(refusal)
            return
        allow = cleanup_recheck.branch_hold_checker(ctx.state_dir, sub, target.decision)
        guard = cleanup_git.BranchDeleteGuard(
            force_worktree=target.force_wt,
            force_branch=target.force_br,
            expected_oid=sub.tip,
            allow_branch_delete=allow,
        )
        if not cleanup_git.remove_worktree_and_branch(
            ctx.git, info, sub.worktree, sub.branch, guard=guard
        ):
            acc.refused.append(cleanup_recheck.remove_failure_reason(sub, allow))
            return
    note = f" (ignored files in {dropped} go with it)" if dropped else ""
    acc.reaped.append(f"{sub.ident}{note}")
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
