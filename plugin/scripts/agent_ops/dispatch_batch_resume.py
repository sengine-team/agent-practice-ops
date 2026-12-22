"""Dispatch batch resume."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree_store as _store
from agent_ops import (
    division_pause,
    verification_batch,
    verification_batch_checks,
)
from agent_ops.dispatch_worktree_batch_finish import (
    finish_batch,
)
from agent_ops.dispatch_worktree_batch_recovery import select_fixup
from agent_ops.dispatch_worktree_merge import (
    integrate_ready,
)
from agent_ops.dispatch_worktree_readiness import readiness_check

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


@dataclass(frozen=True)
class Pass:
    statuses: Mapping[str, str]
    git: Runner | None
    runner: Runner
    state_dir: Path | None

    def integrate(
        self, rec: DispatchWorktree, batch: verification_batch.Batch | None
    ) -> IntegrateResult:
        blocked = readiness_check(rec, self.statuses, self.runner)
        return blocked or integrate_ready(rec, self.git, self.state_dir, batch)


def _resume_batch(
    batch: verification_batch.Batch, records: Sequence[DispatchWorktree], ctx: Pass
) -> list[IntegrateResult]:
    rows = {row.dispatch_id: row for row in _store.load_worktrees(ctx.state_dir)}
    held = division_pause.paused()
    if any(rows[member.dispatch].division in held for member in batch.pending()):
        return [
            records[0].result(
                "pending", "a verification batch member's division is paused"
            )
        ]
    fixup = select_fixup(batch, records, ctx.statuses, ctx.state_dir)
    if isinstance(fixup, _store.DispatchWorktree):
        fixup = integrate_ready(fixup, None, ctx.state_dir, batch)
    if fixup is not None and fixup.detail != "merged-unverified":
        return [fixup]
    return finish_batch(batch, batch.pending(), rows, ctx.state_dir)


def run_group(
    records: Sequence[DispatchWorktree],
    ctx: Pass,
    batch: verification_batch.Batch | None,
) -> list[IntegrateResult]:
    limit = verification_batch_checks.merge_limit(batch) if batch is not None else 0
    if batch is not None and batch.recover():
        return _resume_batch(batch, records, ctx)
    results: list[IntegrateResult] = []
    for rec in records:
        if rec.status == "active":
            results.append(ctx.integrate(rec, batch))
        if batch is not None and len(batch.pending()) >= limit:
            break
    if batch is not None and (pending := batch.pending()):
        rows = {row.dispatch_id: row for row in records}
        by_id = {
            row.dispatch_id: row
            for row in finish_batch(batch, pending, rows, ctx.state_dir)
        }
        return [by_id.get(row.dispatch_id, row) for row in results]
    return results
