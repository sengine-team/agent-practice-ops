"""Launch queued dispatches first in, first out, and list or cancel them."""

from __future__ import annotations

import fcntl
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_gate,
    dispatch_queue_release,
    preempt,
    preempt_admission,
    preempt_format,
)
from agent_ops import dispatch_queue_store as store
from agent_ops.dispatch_queue_cli import cmd_args as cmd_args
from agent_ops.dispatch_queue_cli import list_lines as list_lines
from agent_ops.dispatch_queue_cli import register as register
from agent_ops.divisions import StateReadError, state_path

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult, herdr_launch

    PermFn = Callable[[str, int, str | None], herdr_launch.PermSpec]
    Launch = Callable[[DispatchOptions, store.QueuedDispatch], DispatchResult]

from agent_ops.dispatch_queue_drain import drain_rows as _drain_rows
from agent_ops.dispatch_queue_launch import launch_one as _launch_one
from agent_ops.dispatch_queue_launch import options_for as options_for
from agent_ops.dispatch_queue_launch import report_unreadable as report_unreadable
from agent_ops.dispatch_queue_launch import write_brief as _brief

LONG_WAIT_S = 30 * 60.0


@dataclass(frozen=True)
class DrainResult:
    """What one drain pass did: entries started, failed, and still waiting."""

    started: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    waiting: int = 0
    skipped_locked: bool = False


@contextmanager
def _drain_lock() -> Generator[bool]:
    path = state_path() / "dispatch-queue.drain.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _brief_long_waits(queue: tuple[store.QueuedDispatch, ...], now: float) -> None:
    briefed: set[str] = set()
    try:
        for entry in queue:
            waited = now - entry.queued_at
            if entry.wait_briefed or waited <= LONG_WAIT_S:
                continue
            try:
                _ = _brief(
                    entry,
                    f"Dispatch {entry.id} queued {waited / 60:.0f} min",
                    f"{entry.mode} for {entry.repo} is still waiting: "
                    f"{entry.wait_reason}. "
                    f"Cancel with: agent-ops dispatch-queue cancel {entry.id}",
                    bad=False,
                )
            except StateReadError as exc:
                report_unreadable(exc)
                continue
            briefed.add(entry.id)
    finally:
        if briefed:
            store.mark_briefed(briefed)


def reconcile_preemptions(now: float | None = None) -> list[str]:
    """Auto-resume preemptions whose triggering work completed; return summary lines."""
    resumed = preempt.reconcile_completed(
        now=now, queued_ids_fn=lambda: {entry.id for entry in store.entries()}
    )
    return preempt_format.format_resume(resumed) if resumed.resumed_ids else []


def drain(
    perm_fn: PermFn, *, now: float | None = None, launch: Launch | None = None
) -> DrainResult:
    """Try each entry in order; skip launching ones and brief stale marks once."""
    moment = time.time() if now is None else now
    with _drain_lock() as locked:
        if not locked:
            return DrainResult(skipped_locked=True)
        try:
            _ = preempt.reconcile_completed(
                now=moment, queued_ids_fn=lambda: {e.id for e in store.entries()}
            )
        except StateReadError as exc:
            report_unreadable(exc)  # A bad pause store must not stop the queue.
        all_queued = store.entries(moment)
        holds = preempt_admission.dispatch_holds()
        queue = tuple(e for e in all_queued if holds.permits(e.division, e.priority))
        done = _drain_rows(queue, perm_fn, moment, launch)
        remaining = store.entries()
        attempted = {e.id for e in queue}
        _brief_long_waits(
            tuple(e for e in remaining if e.id in attempted and not e.launching_pid),
            moment,
        )
        left = len(remaining)
        return DrainResult(tuple(done["started"]), tuple(done["failed"]), left)


def release_one(entry_id: str, decision: str, perm_fn: PermFn) -> str:
    """Preview or run one approved row. No drain, global resume or preemption reconciliation."""
    with _drain_lock() as locked:
        if not locked:
            raise ValueError("Drain already running")
        rows = [e for e in store.entries(read_only=True) if e.id == entry_id]
        if len(rows) != 1 or rows[0].launching_pid:
            raise ValueError("Expected one unclaimed queue item")
        entry = rows[0]
        if not decision:
            return dispatch_queue_release.approval_text(entry)
        release = dispatch_queue_release.Release(entry, decision)
        if not release.permits(entry.id, entry.division):
            raise ValueError(
                "Missing current owner approval for this exact item and pause"
            )

        def start(opts: DispatchOptions, row: store.QueuedDispatch) -> DispatchResult:
            return dispatch_gate.dispatch(
                opts, environ={**os.environ, **row.env}, queued=row.id, release=release
            )

        outcome = _launch_one(entry, perm_fn, start, time.time(), release=release)
        if outcome != "started":
            raise ValueError(f"{entry_id}: {outcome}")
        return f"Started only {entry_id} under {decision}"
