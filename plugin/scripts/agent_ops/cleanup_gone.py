"""Close open dispatch records whose worktree was removed outside the reaping pass."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup_gone_checks,
    cleanup_guard,
    cleanup_live,
    cleanup_prune,
    dispatch_worktree,
    merge_holds,
)
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from agent_ops.commands import Runner

_UNREADABLE = "merge hold or remote return state unreadable"


@dataclass(frozen=True)
class GoneRecords:
    """Dispatch IDs to close, and ``id: reason`` for absent worktrees left open."""

    closed: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()


@dataclass(frozen=True)
class Sweep:
    """What the reaping pass already knows about live work."""

    state: Path
    git: Runner
    live: cleanup_live.LiveHerdr
    moment: float
    run_ids: frozenset[str]
    superseded: frozenset[str]
    handled: frozenset[str]
    in_use: Callable[[Path, str], bool]


def summary_parts(closed: Sequence[str], kept: Sequence[str]) -> list[str]:
    if not (closed or kept):
        return []
    return [f"records {len(closed)} closed / {len(kept)} kept"]


def close_gone(
    records: Sequence[dispatch_worktree.DispatchWorktree],
    sweep: Sweep,
    *,
    apply: bool,
) -> GoneRecords:
    """Preview the records safe to close, and with ``apply`` mark them reaped."""
    found = _decide(records, sweep)
    if not (apply and found.closed):
        return found
    return _write(found, records, sweep)


def _write(
    found: GoneRecords,
    records: Sequence[dispatch_worktree.DispatchWorktree],
    sweep: Sweep,
) -> GoneRecords:
    """Decide again under the writers' locks, then update the store once."""
    ids = frozenset(found.closed)
    busy: set[str] = set()
    with ExitStack() as locks:
        for repo in sorted({rec.repo for rec in records if rec.dispatch_id in ids}):
            lock = dispatch_worktree.dispatch_lock(
                Path(repo), sweep.state, fail_fast=True
            )
            try:
                locks.enter_context(lock)
            except BlockingIOError:
                busy.add(repo)
        _ = locks.enter_context(
            merge_holds.hold_lock(merge_holds.store_path(sweep.state))
        )
        # A hold, a returned worktree or a new commit may have arrived meanwhile.
        fresh = [
            rec
            for rec in dispatch_worktree.load_worktrees(sweep.state)
            if rec.dispatch_id in ids
        ]
        again = _decide([rec for rec in fresh if rec.repo not in busy], sweep)
        if again.closed:
            # Logged first, so a wrong close can always be undone.
            was = {rec.dispatch_id: rec.status for rec in fresh}
            previous = {ident: was[ident] for ident in again.closed}
            log_event("dispatch-records-closed", previous=previous)
        dispatch_worktree.finish_records(frozenset(again.closed), "reaped", sweep.state)
    waiting = (
        f"{rec.dispatch_id}: dispatch lock busy" for rec in fresh if rec.repo in busy
    )
    return GoneRecords(
        again.closed, tuple(sorted((*found.kept, *again.kept, *waiting)))
    )


def _absent(path: Path) -> bool:
    """True only when the filesystem says so; any other error is not absence."""
    try:
        _ = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _as_active(
    rec: dispatch_worktree.DispatchWorktree,
) -> dispatch_worktree.DispatchWorktree:
    return replace(rec, status="active")


@dataclass(frozen=True)
class _Guards:
    held: frozenset[str]
    offload: Mapping[str, str]
    live_ids: frozenset[str]
    old_before: float
    in_use: Callable[[Path, str], bool]

    def refusal(self, rec: dispatch_worktree.DispatchWorktree) -> str:
        ident, tree = rec.dispatch_id, Path(rec.worktree)
        why = ""
        if ident in self.held or rec.branch in self.held:
            why = "open merge hold"
        elif merge_holds.fenced(ident):
            why = "fenced for retirement"
        elif not rec.created_at <= self.old_before:
            why = "within grace period"
        elif not tree.is_relative_to(rec.repo):
            why = "worktree outside the repo"
        elif tree.parent.is_symlink() and not tree.parent.is_dir():
            why = "worktree folder unreadable"
        elif ident in self.live_ids or self.in_use(tree, rec.branch):
            why = "live"
        return why or self.offload.get(ident, "")


def _decide(
    records: Sequence[dispatch_worktree.DispatchWorktree], sweep: Sweep
) -> GoneRecords:
    gone = [
        rec
        for rec in records
        if rec.status in ("active", "conflict")
        and rec.dispatch_id not in sweep.handled
        and _absent(Path(rec.worktree))
    ]
    idents = [rec.dispatch_id for rec in gone]
    held = cleanup_gone_checks.held_keys(sweep.state)
    offload = cleanup_gone_checks.offload_refusals(sweep.state, idents)
    if held is None or offload is None:
        return GoneRecords(kept=tuple(sorted(f"{i}: {_UNREADABLE}" for i in idents)))
    # The liveness check only looks at active rows, so present conflicts as active.
    live_ids = cleanup_live.active_dispatch_ids(
        tuple(map(_as_active, gone)),
        sweep.state,
        sweep.live,
        sweep.moment,
        superseded_merged_ids=sweep.superseded,
    )
    guards = _Guards(
        held,
        offload,
        live_ids | sweep.run_ids,
        sweep.moment - cleanup_prune.ABANDONED_DIRTY_AGE_S,
        sweep.in_use,
    )
    refusals = {rec.dispatch_id: why for rec in gone if (why := guards.refusal(rec))}
    landed = [rec for rec in gone if rec.dispatch_id not in refusals]
    refusals |= cleanup_gone_checks.branch_refusals(sweep.git, landed)
    refusals |= cleanup_guard.batch_refusals(sweep.git, gone)
    return GoneRecords(
        tuple(sorted(set(idents).difference(refusals))),
        tuple(sorted(map(": ".join, refusals.items()))),
    )
