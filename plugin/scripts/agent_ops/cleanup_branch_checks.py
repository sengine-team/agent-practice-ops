"""Cleanup branch checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_branches,
    cleanup_git,
    cleanup_recheck,
    cleanup_supersession,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dirty_report import DivisionMap


Kind = cleanup_branches.Kind
type LateRefusal = Callable[[str, Path, str], str]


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
    late_refusal: LateRefusal | None = None


def branch_refusal(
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
