"""Entry points for deterministic dispatch integration passes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.dispatch_worktree_batch import (
    has_pending_batch,
    integrate_group,
)
from agent_ops.dispatch_worktree_store import report_unreadable, require_launch_state

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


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

    def integrate(group: list[DispatchWorktree]) -> list[IntegrateResult]:
        try:
            for rec in group:
                require_launch_state(rec.division, state_dir)
            return integrate_group(group, statuses, git, state_dir)
        except divisions.StateReadError as exc:
            report_unreadable(exc)
            return []

    if len(ready) < 2:
        return integrate(ready[0]) if ready else []
    # Each repository owns its dispatch lock and batch lease. Preserve report order.
    with ThreadPoolExecutor(max_workers=min(4, len(ready))) as pool:
        return [row for results in pool.map(integrate, ready) for row in results]
