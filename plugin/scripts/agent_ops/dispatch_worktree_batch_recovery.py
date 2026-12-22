"""Select the single authorized recovery dispatch for a held batch."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, verification_batch
from agent_ops.commands import make_runner
from agent_ops.dispatch_worktree_batch_disposition import terminal_hold
from agent_ops.dispatch_worktree_readiness import readiness_check
from agent_ops.dispatch_worktree_store import (
    RECOVERY_SCOPE,
    RecoveryRequest,
    dispatch_lock,
)
from agent_ops.dispatch_worktree_target import gate_readiness

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.dispatch_worktree_store import (
        DispatchWorktree,
        IntegrateResult,
    )
    from agent_ops.verification_batch import Batch, FullResult, Member


def recovery_goal(failed: str) -> str:
    return f"Repair verification batch {failed}."


def request_recovery(
    batch: Batch, rec: DispatchWorktree, result: FullResult
) -> RecoveryRequest | None:
    failed = batch.pending()[-1].merge
    events = batch.active_events()
    if any(row.kind == "recovery-queued" for row in events):
        return None
    requested = next(
        (row for row in reversed(events) if row.kind == "recovery-requested"), None
    )
    if requested is None:
        dispatch = divisions.make_id("d", time.time())
    else:
        dispatch = requested.fields.get("dispatch")
        if not isinstance(dispatch, str) or not dispatch:
            return None
    request = RecoveryRequest(
        rec.repo,
        rec.division,
        failed,
        str(result.log),
        f"batch-{failed}",
        recovery_goal(failed),
        dispatch,
    )
    if requested is None:
        batch.record(
            "recovery-requested",
            commit=failed,
            queue_id=request.key,
            goal=request.goal,
            dispatch=dispatch,
        )
    return request


def _reserved_dispatch(batch: Batch, last: Member, bound: str) -> str:
    active = batch.active_events()
    if last.dispatch == bound or any(row.kind == "push-pending" for row in active):
        return ""
    requested = next(
        (row for row in reversed(active) if row.kind == "recovery-requested"), None
    )
    if requested is None:
        return ""
    reserved = requested.fields.get("dispatch")
    if not isinstance(reserved, str) or not reserved or (bound and bound != reserved):
        return ""
    return reserved


def _reserved_record(
    records: Sequence[DispatchWorktree], goal: str, tip: str, reserved: str
) -> DispatchWorktree | None:
    return next(
        (
            row
            for row in records
            if (row.status, row.goal, row.base_commit, row.scope)
            == ("active", goal, tip, RECOVERY_SCOPE)
            and row.dispatch_id == reserved
        ),
        None,
    )


def select_fixup(
    batch: Batch,
    records: Sequence[DispatchWorktree],
    statuses: Mapping[str, str],
    state_dir: Path | None,
) -> DispatchWorktree | IntegrateResult | None:
    """Return the bound recovery candidate, a readiness blocker, or no recovery."""
    rows = batch.pending()
    last = rows[-1]
    if terminal_hold(batch) is not None:
        return None
    bound = batch.recovery_dispatch()
    reserved = _reserved_dispatch(batch, last, bound)
    if not reserved:
        return None
    tip = batch.tip()
    goal = recovery_goal(last.merge)
    rec = _reserved_record(records, goal, tip, reserved)
    if rec is None:
        return None
    blocked = readiness_check(rec, statuses, batch.git) or gate_readiness(
        rec, state_dir
    )
    if blocked is not None:
        return blocked
    if not bound:
        batch.record("recovery-bound", dispatch=reserved, failed=last.merge)
    return rec


def deliver_recovery(
    request: RecoveryRequest,
    submit: Callable[[RecoveryRequest], None],
) -> None:
    repo = Path(request.repo)
    with dispatch_lock(repo):
        batch = verification_batch.tracked_batch(repo, "master", make_runner("git"))
        if batch is None:
            return
        events = batch.active_events()
        if any(row.kind == "recovery-queued" for row in events):
            return
        if any(
            row.kind == "recovery-requested"
            and row.fields.get("queue_id") == request.key
            and row.fields.get("dispatch") == request.dispatch_id
            for row in events
        ):
            submit(request)
            batch.record("recovery-queued", queue_id=request.key, commit=request.failed)
