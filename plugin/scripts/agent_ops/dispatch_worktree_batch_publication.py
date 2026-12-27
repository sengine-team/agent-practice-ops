"""Check holds and publish an exact verified integration commit."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import verification_push
from agent_ops.dispatch_worktree_finish import resolve_batch_blockers
from agent_ops.dispatch_worktree_gate import merge_hold_refusal
from agent_ops.dispatch_worktree_target import (
    gate_readiness,
    push_landed_target,
    should_push_target,
)
from agent_ops.division_pause import paused
from agent_ops.local_publication import publication_mode, unreadable

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult
    from agent_ops.verification_batch import Batch, Member


def _internal_blockers(
    batch: Batch, members: Sequence[Member], commit: str
) -> frozenset[str]:
    commits = {member.merge for member in members} | {commit}
    return frozenset(
        brief_id
        for row in batch.active_events()
        if isinstance(brief_id := row.fields.get("brief_id"), str)
        and (
            (
                row.kind in ("red-batch-blocker", "held-batch-blocker")
                and row.fields.get("commit") in commits
            )
            or (row.kind == "push-failed" and row.fields.get("commit") == commit)
        )
    )


def member_hold(
    batch: Batch,
    members: Sequence[Member],
    records: Mapping[str, DispatchWorktree],
    state_dir: Path | None,
    commit: str,
) -> IntegrateResult | None:
    ignored = _internal_blockers(batch, members, commit)
    held_divisions = paused()
    for member in members:
        rec = records[member.dispatch]
        if rec.division in held_divisions:
            return rec.result(
                "pending", "a verification batch member's division is paused"
            )
        if held := gate_readiness(rec, state_dir, ignored=ignored):
            return held
        if hold := merge_hold_refusal(
            rec, batch.target, batch.git, state_dir, tip=member.candidate
        ):
            return rec.result("pending", hold.describe(), brief_id=hold.id)
    last = records[members[-1].dispatch]
    push_hold = verification_push.push_hold(
        last.repo, batch.target, state_dir=state_dir
    )
    if (
        push_hold is not None
        and push_hold.commit != commit
        and publication_mode(last.repo, batch.git) != "local-only"
    ):
        return last.result("pending", push_hold.detail, brief_id=push_hold.brief_id)
    return None


def _push_steps(batch: Batch, commit: str) -> set[str]:
    return {
        row.kind for row in batch.active_events() if row.fields.get("commit") == commit
    }


def _already_published(batch: Batch, commit: str, steps: set[str]) -> bool:
    if "push-verified" in steps:
        return True
    pending = "push-pending" in steps
    if publication_mode(str(batch.repo), batch.git) == "local-only":
        if pending:
            # The push will never happen; finish the batch on this machine.
            batch.record("push-skipped", commit=commit)
        return pending
    published = (
        (pending or batch.tip() != commit)
        and should_push_target(str(batch.repo), batch.target, batch.git)
        and verification_push.verify_on_origin(
            batch.repo, batch.target, commit, batch.git
        ).on_origin
    )
    if published:
        batch.record("push-verified", commit=commit)
    return published


def can_resume_publication(batch: Batch, commit: str) -> bool:
    """Permit an exact tip or any commit still in the target branch's ancestry."""
    return (
        batch.tip() == commit
        or batch.run("merge-base", "--is-ancestor", commit, batch.ref)[0] == 0
    )


def _clear_published_hold(batch: Batch, commit: str, state_dir: Path | None) -> None:
    held = verification_push.push_hold(batch.repo, batch.target, state_dir=state_dir)
    if (
        held is not None
        and held.commit == commit
        and verification_push.clear_push_hold(
            batch.repo, batch.target, expected=held, state_dir=state_dir
        )
        and held.brief_id
    ):
        _ = resolve_batch_blockers((held.brief_id,), state_dir=state_dir)


def push_batch(
    batch: Batch,
    members: Sequence[Member],
    records: Mapping[str, DispatchWorktree],
    state_dir: Path | None,
    commit: str,
) -> IntegrateResult | None:
    if held := member_hold(batch, members, records, state_dir, commit):
        return held
    rec = records[members[-1].dispatch]
    if publication_mode(rec.repo, batch.git) == "unknown":
        return rec.result("pending", unreadable(rec.repo))
    if not can_resume_publication(batch, commit):
        return rec.result("pending", "Integration target moved before publication.")
    steps = _push_steps(batch, commit)
    if _already_published(batch, commit, steps):
        _clear_published_hold(batch, commit, state_dir)
        return None
    return _push_exact(batch, rec, state_dir, commit, pending="push-pending" in steps)


def _push_exact(
    batch: Batch,
    rec: DispatchWorktree,
    state_dir: Path | None,
    commit: str,
    *,
    pending: bool,
) -> IntegrateResult | None:
    if not should_push_target(rec.repo, batch.target, batch.git):
        if pending:
            return rec.result(
                "pending", "The pending target has no publication remote."
            )
        return None
    if not pending:
        batch.record("push-pending", commit=commit)
    ok, detail, brief_id = push_landed_target(
        rec, (batch.target, commit), batch.git, state_dir=state_dir
    )
    if not ok:
        batch.record("push-failed", commit=commit, brief_id=brief_id)
        return rec.result("pending", detail, brief_id=brief_id)
    batch.record("push-verified", commit=commit)
    return None
