"""Entry points for deterministic dispatch integration passes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.dispatch_worktree_batch import (
    has_pending_batch,
    integrate_group,
)
from agent_ops.dispatch_worktree_store import (
    report_unreadable,
    require_launch_state,
    require_readable,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


def _unreadable_divisions(
    groups: list[list[DispatchWorktree]], state_dir: Path | None
) -> set[str] | None:
    """Report divisions whose brief queue cannot be read; None holds every one."""
    try:
        require_launch_state("", state_dir)
    except divisions.StateReadError as exc:
        report_unreadable(exc)
        return None
    bad: set[str] = set()
    for name in sorted({r.division for g in groups for r in g if r.status == "active"}):
        try:
            require_readable(name, state_dir)
        except divisions.StateReadError as exc:
            report_unreadable(exc)
            bad.add(name)
    return bad


def _usable(
    group: list[DispatchWorktree], bad: set[str], git: Runner | None
) -> list[DispatchWorktree]:
    """A bad division holds its own records; a pending batch holds the repo."""
    kept = [r for r in group if r.status != "active" or r.division not in bad]
    if len(kept) == len(group):
        return group
    held = git is None and has_pending_batch(group[0])
    return kept if not held and any(r.status == "active" for r in kept) else []


def integrate_pass(
    eligible: Sequence[DispatchWorktree],
    statuses: Mapping[str, str],
    git: Runner | None,
    state_dir: Path | None,
) -> list[IntegrateResult]:
    groups: dict[str, list[DispatchWorktree]] = {}
    for rec in eligible:
        groups.setdefault(rec.repo, []).append(rec)
    ready = [
        group
        for group in groups.values()
        if any(rec.status == "active" for rec in group)
        or (git is None and has_pending_batch(group[0]))
    ]

    if (bad := _unreadable_divisions(ready, state_dir)) is None:
        return []

    def integrate(group: list[DispatchWorktree]) -> list[IntegrateResult]:
        kept = _usable(group, bad, git)
        try:
            if not kept:
                return []
            return integrate_group(kept, statuses, git, state_dir)
        except divisions.StateReadError as exc:
            report_unreadable(exc)
            return []

    if len(ready) < 2:
        return integrate(ready[0]) if ready else []
    # Each repository owns its dispatch lock and batch lease. Preserve report order.
    with ThreadPoolExecutor(max_workers=min(4, len(ready))) as pool:
        return [row for results in pool.map(integrate, ready) for row in results]
