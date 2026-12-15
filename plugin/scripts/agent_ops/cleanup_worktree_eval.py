"""Per-worktree safety checks and dirty/unmerged classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent_ops import cleanup_git, dirty_report

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dirty_report import DivisionMap

Kind = Literal["dispatch", "run"]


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
    held_keys: frozenset[str] = frozenset()


@dataclass
class SweepAcc:
    """Mutable tally gathered across repositories during one sweep."""

    reaped: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    branches_pruned: list[str] = field(default_factory=list)
    dirty_items: list[dirty_report.DirtyItem] = field(default_factory=list)
    reaped_dispatch_ids: list[str] = field(default_factory=list)


def _matches_live_run(names: tuple[str, ...], live_run_ids: frozenset[str]) -> bool:
    """True when a ``run-<id>-...`` folder or ``run/<id>/...`` branch is live."""
    prefixes = tuple(f"{cleanup_git.RUN_PREFIX}{rid}-" for rid in live_run_ids)
    return any(f"{n.replace('/', '-')}-".startswith(prefixes) for n in names)


def _classify(name: str, *, include_runs: bool) -> tuple[Kind, str, str] | None:
    if name.startswith(cleanup_git.DISPATCH_PREFIX):
        return (
            "dispatch",
            name.removeprefix(cleanup_git.DISPATCH_PREFIX),
            cleanup_git.DISPATCH_BRANCH,
        )
    if include_runs and name.startswith(cleanup_git.RUN_PREFIX):
        return "run", name, cleanup_git.RUN_BRANCH
    return None


def _is_active(ident: str, worktree: Path, branch: str, ctx: EvalContext) -> bool:
    names = (worktree.name, branch)
    busy = cleanup_git.path_busy(worktree, ctx.busy_cwds)
    return busy or ident in ctx.active_ids or _matches_live_run(names, ctx.live_run_ids)


def _branch_refusal(
    info: cleanup_git.RepoInfo,
    worktree: Path,
    spec: tuple[Kind, str, str],
    ctx: EvalContext,
) -> tuple[str | None, str, bool]:
    kind, ident, expected_prefix = spec
    meta = info.worktrees.get(worktree.resolve())
    reuse = meta is not None and not meta.detached and meta.branch
    branch = (
        meta.branch if reuse and meta else cleanup_git.branch_name(ctx.git, worktree)
    )
    reason: str | None = None
    unmerged = False
    if (meta is not None and meta.detached) or branch == "HEAD":
        reason = f"{ident}: detached HEAD"
    elif not branch.startswith(expected_prefix):
        reason = f"{ident}: not a {kind} branch"
    elif info.base is None:
        reason = f"{ident}: no integration branch"
    elif branch in {info.base, info.current_branch}:
        reason = f"{ident}: protected branch"
    elif not cleanup_git.is_merged(ctx.git, info.repo, branch, info.base):
        reason = f"{ident}: unmerged"
        unmerged = True
    return reason, branch, unmerged


def _div_hint(kind: Kind, ident: str, ctx: EvalContext) -> str:
    divs = ctx.divisions_by_dispatch
    return divs.get(ident, "") if kind == "dispatch" and divs is not None else ""


def _handle_clean(
    info: cleanup_git.RepoInfo,
    worktree: Path,
    spec: tuple[Kind, str, str],
    ctx: EvalContext,
    acc: SweepAcc,
) -> None:
    kind, ident, _prefix = spec
    refusal, branch, is_unmerged = _branch_refusal(info, worktree, spec, ctx)
    if refusal is not None:
        acc.refused.append(refusal)
        awaiting_merge = kind == "dispatch" and ident in ctx.pending_integration_ids
        if is_unmerged and not awaiting_merge:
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
        return
    if ctx.apply and not cleanup_git.remove_worktree_and_branch(
        ctx.git, info, worktree, branch
    ):
        acc.refused.append(f"{ident}: remove failed")
        return
    acc.reaped.append(ident)
    if kind == "dispatch":
        acc.reaped_dispatch_ids.append(ident)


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
    if status.returncode == 0 and not status.stdout.strip():
        return False
    acc.refused.append(f"{ident}: dirty")
    hints = dirty_report.InspectHints(
        repo=info.repo,
        base=info.base,
        division=_div_hint(kind, ident, ctx),
        status_text=status.stdout if status.returncode == 0 else None,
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
    spec = None if invalid else _classify(worktree.name, include_runs=ctx.include_runs)
    if spec is None:
        return
    kind, ident, _prefix = spec
    meta = info.worktrees.get(worktree.resolve())
    if _is_active(ident, worktree, "" if meta is None else meta.branch, ctx):
        acc.refused.append(f"{ident}: active")
    elif meta is None:
        acc.refused.append(f"{ident}: not a git worktree")
    elif meta.locked:
        acc.refused.append(f"{ident}: locked")
    elif meta.branch in ctx.held_keys or (
        kind == "dispatch" and ident in ctx.held_keys
    ):
        acc.refused.append(f"{ident}: merge hold")
    elif not _handle_dirty(info, worktree, spec, ctx, acc):
        _handle_clean(info, worktree, spec, ctx, acc)
