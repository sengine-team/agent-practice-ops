"""Publish verified batches or record and route their recovery."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, ledger, verification_batch, verification_batch_checks
from agent_ops import dispatch_worktree_store as _store
from agent_ops.dispatch_worktree_batch_disposition import (
    HELD_BRIEF_COOLDOWN_S as HELD_BRIEF_COOLDOWN_S,
)
from agent_ops.dispatch_worktree_batch_disposition import (
    prepare_rollback,
    recent_held_brief,
    record_terminal_hold,
    rollback_policy_matches,
    terminal_detail,
    terminal_hold,
)
from agent_ops.dispatch_worktree_batch_publication import (
    can_resume_publication,
    member_hold,
    push_batch,
)
from agent_ops.dispatch_worktree_batch_recovery import request_recovery
from agent_ops.dispatch_worktree_finish import (
    finalize_clean_merge,
    resolve_batch_blockers,
)
from agent_ops.dispatch_worktree_run import is_completed_run

if TYPE_CHECKING:
    from agent_ops.dispatch_worktree_store import DispatchWorktree, IntegrateResult


def batch_blocker(
    batch: verification_batch.Batch,
    rec: DispatchWorktree,
    detail: str,
    state_dir: Path | None,
    *,
    now: float | None = None,
) -> IntegrateResult:
    members = batch.pending()
    tip = members[-1].merge if members else batch.tip()
    prior = recent_held_brief(batch, tip, time.time() if now is None else now)
    if prior and batch.entries()[-1].kind != "full-storage-retry-held":
        return rec.result("pending", detail, brief_id=prior)
    brief = briefs.add_brief(
        briefs.BriefInput(
            rec.division,
            f"Batch verification held at {tip[:12]}",
            f"{detail}\nTarget: {batch.ref}\nMembers: {', '.join(row.dispatch for row in members)}",
            "blocker",
            Path(rec.repo).name,
            rec.dispatch_id,
        ),
        state_dir=state_dir,
        reuse_open=True,
    )
    batch.record("held-batch-blocker", commit=tip, brief_id=brief.id)
    return rec.result("pending", detail, brief_id=brief.id)


@dataclass(frozen=True)
class _Resolution:
    batch: verification_batch.Batch
    members: list[verification_batch.Member]
    records: dict[str, DispatchWorktree]
    state_dir: Path | None

    def finish(self) -> list[IntegrateResult]:
        batch, member = self.batch, self.members[-1]
        rec = self.records[member.dispatch]
        if terminal := terminal_hold(batch):
            return [
                batch_blocker(
                    batch,
                    rec,
                    terminal_detail(terminal),
                    self.state_dir,
                )
            ]
        result = batch.result(member.merge)
        if (result is None or result.passed) and not can_resume_publication(
            batch, member.merge
        ):
            return [
                batch_blocker(
                    batch,
                    rec,
                    "Integration target moved before batch verification.",
                    self.state_dir,
                )
            ]
        result = batch.verify_pending(member.merge, result)
        if not result.passed:
            return self.red(result)
        if batch.recovery_dispatch() == member.dispatch:
            return self.fixup(member.merge)
        return self.green(result)

    def mark_reverted(
        self, members: list[verification_batch.Member], recovered: str
    ) -> None:
        _ = resolve_batch_blockers(
            verification_batch.blocker_brief_ids(self.batch),
            state_dir=self.state_dir,
        )
        _store.finish_records(
            frozenset(row.dispatch for row in members), "reverted", self.state_dir
        )
        self.batch.record(
            "reverted",
            commit=recovered,
            failed=members[-1].merge,
            candidates=[row.candidate for row in members],
            dispatches=[row.dispatch for row in members],
        )

    def red(self, result: verification_batch.FullResult) -> list[IntegrateResult]:
        batch, members = self.batch, self.members
        last = members[-1]
        reverted = prepare_rollback(batch, members, self._rollback_permitted)
        if reverted:
            return self._finish_rollback(reverted, result)
        rec = self.records[last.dispatch]
        if batch.recovery_dispatch() == last.dispatch:
            record_terminal_hold(batch, members, result)
            event = terminal_hold(batch)
            assert event is not None
            return [batch_blocker(batch, rec, terminal_detail(event), self.state_dir)]
        blocker = self._red_blocker(rec, result)
        return [replace(blocker, recovery=request_recovery(batch, rec, result))]

    def _finish_rollback(
        self, reverted: str, result: verification_batch.FullResult
    ) -> list[IntegrateResult]:
        if not rollback_policy_matches(
            self.batch, self.members
        ) or not verification_batch_checks.clean_target(self.batch):
            rec = self.records[self.members[-1].dispatch]
            return [
                rec.result(
                    "pending",
                    "Rollback publication waits for the pinned policy and a clean master checkout.",
                )
            ]
        if held := self._push(reverted):
            return [held]
        self.mark_reverted(self.members, reverted)
        return [
            self.records[row.dispatch].result(
                "reverted", f"Batch failed. Log: {result.log}"
            )
            for row in self.members
        ]

    def _red_blocker(
        self, rec: DispatchWorktree, result: verification_batch.FullResult
    ) -> IntegrateResult:
        failed = self.members[-1].merge
        prior = next(
            (
                row.fields.get("brief_id")
                for row in reversed(self.batch.active_events())
                if row.kind == "red-batch-blocker"
                and row.fields.get("commit") == failed
            ),
            "",
        )
        detail = f"Batch failed and safe recovery is unavailable. Log: {result.log}"
        if isinstance(prior, str) and prior:
            return rec.result("pending", detail, brief_id=prior)
        blocker = batch_blocker(self.batch, rec, detail, self.state_dir)
        self.batch.record("red-batch-blocker", commit=failed, brief_id=blocker.brief_id)
        return blocker

    def _rollback_permitted(self, commit: str) -> bool:
        return (
            rollback_policy_matches(self.batch, self.members)
            and member_hold(
                self.batch, self.members, self.records, self.state_dir, commit
            )
            is None
        )

    def green(self, result: verification_batch.FullResult) -> list[IntegrateResult]:
        batch, last = self.batch, self.members[-1]
        rec = self.records[last.dispatch]
        if not can_resume_publication(batch, last.merge):
            return [
                batch_blocker(
                    batch,
                    rec,
                    "Integration target moved during full verification.",
                    self.state_dir,
                )
            ]
        if held := self._push(last.merge):
            return [held]
        _ = resolve_batch_blockers(
            verification_batch.blocker_brief_ids(batch), state_dir=self.state_dir
        )
        outcomes = [self.publish(member) for member in self.members]
        batch.record("published", commit=last.merge, log=str(result.log))
        return outcomes

    def publish(self, member: verification_batch.Member) -> IntegrateResult:
        rec = self.records[member.dispatch]
        if any(
            row.kind == "member-published"
            and row.fields.get("dispatch") == member.dispatch
            for row in self.batch.active_events()
        ):
            return rec.result("merged")
        if is_completed_run(rec):
            self._publish_run(member)
        result = finalize_clean_merge(
            rec, member.candidate, self.batch.git, self.state_dir, landed=member.merge
        )
        self.batch.record(
            "member-published",
            dispatch=member.dispatch,
            candidate=member.candidate,
            commit=member.merge,
        )
        return result

    def _publish_run(self, member: verification_batch.Member) -> None:
        folder = self.batch.folder.parents[1] / member.dispatch
        if not any(
            row.kind == "batch-published" and row.fields.get("commit") == member.merge
            for row in ledger.read(folder)
        ):
            ledger.append(
                folder,
                "batch-published",
                time.time(),
                candidate=member.candidate,
                commit=member.merge,
            )

    def fixup(self, commit: str) -> list[IntegrateResult]:
        if held := self._push(commit):
            return [held]
        outcome = self.publish(self.members[-1])
        self.mark_reverted(self.members[:-1], commit)
        return [outcome]

    def _push(self, commit: str) -> IntegrateResult | None:
        return push_batch(
            self.batch, self.members, self.records, self.state_dir, commit
        )


def finish_batch(
    batch: verification_batch.Batch,
    members: list[verification_batch.Member],
    rows: dict[str, DispatchWorktree],
    state_dir: Path | None,
) -> list[IntegrateResult]:
    return _Resolution(batch, members, rows, state_dir).finish()
