"""Coordinate full verification and publication for one integration target."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import dispatch_worktree_store as _store
from agent_ops import (
    verification_batch,
)
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_batch_finish import (
    batch_blocker,
)
from agent_ops.dispatch_worktree_store import dispatch_lock
from agent_ops.dispatch_worktree_target import (
    integration_branch,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


from agent_ops.dispatch_batch_resume import Pass as _Pass
from agent_ops.dispatch_batch_resume import run_group as _run_group


def _batch_for(rec: DispatchWorktree, git: Runner) -> verification_batch.Batch | None:
    batch = verification_batch.tracked_batch(Path(rec.repo), "master", git)
    if batch is not None and (
        batch.pending()
        or (
            verification_batch.enabled(batch)
            and integration_branch(rec.repo, git) == "master"
        )
    ):
        return batch
    return None


def has_pending_batch(rec: DispatchWorktree) -> bool:
    batch = verification_batch.tracked_batch(
        Path(rec.repo), "master", make_runner("git")
    )
    return batch is not None and bool(batch.pending())


@contextmanager
def _checking(
    batch: verification_batch.Batch, state_dir: Path | None, lock: ExitStack
) -> Generator[None]:
    """Keep the batch lease while making the launch lock available during CI."""
    from agent_ops import merge_holds

    ids = {member.dispatch for member in batch.pending()}

    def snapshot() -> dict[str, DispatchWorktree]:
        return {
            row.dispatch_id: row
            for row in _store.load_worktrees(state_dir)
            if row.dispatch_id in ids
        }

    before = snapshot()
    lock.close()
    try:
        yield
    finally:
        _ = lock.enter_context(dispatch_lock(batch.repo, state_dir))
    if (
        before.keys() != ids
        or before != snapshot()
        or any(merge_holds.fenced(key) for key in ids)
    ):
        raise ValueError("Batch worker records changed during full verification")


def _leased_group(
    records: Sequence[DispatchWorktree],
    ctx: _Pass,
    batch: verification_batch.Batch,
    lock: ExitStack,
) -> list[IntegrateResult]:
    with ExitStack() as owner:
        try:
            _ = owner.enter_context(batch.lease())
        except BlockingIOError:
            return [
                records[0].result("pending", "full verification already in progress")
            ]
        leased = replace(batch, checking=partial(_checking, batch, ctx.state_dir, lock))
        return _run_group(records, ctx, leased)


def integrate_locked_group(
    lock: ExitStack,
    records: Sequence[DispatchWorktree],
    statuses: Mapping[str, str],
    git: Runner | None,
    state_dir: Path | None,
) -> list[IntegrateResult]:
    from agent_ops import merge_holds

    records = [r for r in records if not merge_holds.fenced(r.dispatch_id)]
    if not records:
        return []
    rec = records[0]
    git_run = make_runner("git") if git is None else git
    batch = None
    try:
        if git is None:
            batch = _batch_for(rec, git_run)
        if batch and any(merge_holds.fenced(m.dispatch) for m in batch.pending()):
            return [rec.result("deferred", "retired batch member")]
        ctx = _Pass(statuses, git, git_run, state_dir)
        if batch is None:
            return _run_group(records, ctx, None)
        return _leased_group(records, ctx, batch, lock)
    except (KeyError, OSError, ValueError) as exc:
        if batch is not None:
            return [batch_blocker(batch, rec, str(exc), state_dir)]
        return [row.result("deferred", str(exc)) for row in records]


def integrate_group(
    records: Sequence[DispatchWorktree],
    statuses: Mapping[str, str],
    git: Runner | None,
    state_dir: Path | None,
) -> list[IntegrateResult]:
    """Integrate ready standalone dispatches for one repository under its lock."""
    with ExitStack() as lock:
        _ = lock.enter_context(dispatch_lock(Path(records[0].repo), state_dir))
        return integrate_locked_group(lock, records, statuses, git, state_dir)
