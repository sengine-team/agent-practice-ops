"""Persist terminal recovery holds and validate rollback evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.dispatch_worktree_batch_publication import can_resume_publication
from agent_ops.verification_batch import POLICY_FILE, enabled
from agent_ops.verification_batch_checks import (
    restores_pre_batch_tree,
    revert,
    rollback_tip,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops import ledger
    from agent_ops.verification_batch import Batch, FullResult, Member


def terminal_hold(batch: Batch) -> ledger.Entry | None:
    """Return the final disposition for a failed recovery, if it was recorded."""
    return next(
        (row for row in reversed(batch.active_events()) if row.kind == "terminal-held"),
        None,
    )


def terminal_detail(event: ledger.Entry) -> str:
    failed = event.fields.get("failed")
    log = event.fields.get("log")
    detail = "Batch recovery has a terminal hold."
    if isinstance(failed, str) and failed:
        detail += f" Failed merge: {failed}."
    if isinstance(log, str) and log:
        detail += f" Log: {log}"
    return detail


def record_terminal_hold(
    batch: Batch, members: Sequence[Member], result: FullResult
) -> None:
    if terminal_hold(batch) is not None:
        return
    last = members[-1]
    batch.record(
        "terminal-held",
        batch=members[0].merge,
        failed=last.merge,
        dispatch=last.dispatch,
        ref=batch.ref,
        tip=batch.tip(),
        log=str(result.log),
        members=[row.dispatch for row in members],
    )


def rollback_policy_matches(batch: Batch, members: list[Member]) -> bool:
    """Require the enabled policy pinned at the pre-batch commit through rollback."""
    pinned = batch.run("rev-parse", "--verify", f"{members[0].previous}:{POLICY_FILE}")
    return (
        pinned[0] == 0
        and batch.run("rev-parse", "--verify", f"{members[-1].merge}:{POLICY_FILE}")
        == pinned
        and batch.run("rev-parse", "--verify", f"{batch.ref}:{POLICY_FILE}") == pinned
        and enabled(batch)
    )


def verified_rollback(batch: Batch, members: list[Member], commit: str) -> bool:
    result = batch.result(commit)
    return bool(
        result
        and result.passed
        and restores_pre_batch_tree(
            batch, members[0].previous, members[-1].merge, commit
        )
    )


def prepare_rollback(
    batch: Batch, members: list[Member], permit: Callable[[str], bool]
) -> str | None:
    """Resume a verified rollback or prepare it under the current holds."""
    failed = members[-1].merge
    existing = rollback_tip(batch, failed)
    if (
        existing
        and verified_rollback(batch, members, existing)
        and can_resume_publication(batch, existing)
    ):
        return existing
    return revert(batch, members, permit=lambda: permit(existing or failed))


HELD_BRIEF_COOLDOWN_S = 1800.0


def recent_held_brief(batch: Batch, commit: str, now: float) -> str:
    """Return a prior held-batch brief ID if emitted within the cooldown window."""
    for row in reversed(batch.active_events()):
        if row.kind == "held-batch-blocker" and row.fields.get("commit") == commit:
            prior = row.fields.get("brief_id")
            if (
                isinstance(prior, str)
                and prior
                and now - row.time < HELD_BRIEF_COOLDOWN_S
            ):
                return prior
            break
    return ""
