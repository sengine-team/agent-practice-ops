"""Launch queued dispatches first in, first out, and list or cancel them."""

from __future__ import annotations

import fcntl
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    dispatch_gate,
    dispatch_worker,
    preempt,
    preempt_admission,
    preempt_format,
    preempt_store,
    priority,
    review_backpressure,
)
from agent_ops import dispatch_queue_store as store
from agent_ops.dispatch_queue_cli import cmd_args as cmd_args
from agent_ops.dispatch_queue_cli import list_lines as list_lines
from agent_ops.dispatch_queue_cli import register as register
from agent_ops.divisions import state_path

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult, herdr_launch

    PermFn = Callable[[str, int, str | None], herdr_launch.PermSpec]
    Launch = Callable[[DispatchOptions, store.QueuedDispatch], DispatchResult]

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


def options_for(entry: store.QueuedDispatch, perm_fn: PermFn) -> DispatchOptions:
    """Rebuild the original dispatch request, keeping repo, mode, kind, name and division."""
    mode = dispatch_worker.parse_mode(entry.mode)
    override = entry.permissions or None
    return dispatch_worker.DispatchOptions(
        repo=entry.repo,
        task=entry.task,
        mode=mode,
        kind=entry.kind,
        name=entry.name,
        permissions=perm_fn(dispatch_worker.perm_role(mode), 1, override),
        model=entry.model or None,
        strength=entry.strength,
        effort=entry.effort,
        machine=entry.machine,
        workload=entry.workload,
        gpu=entry.gpu,
        profile=entry.profile,
        permissions_override=entry.permissions,
        division=entry.division,
        hold_reason=entry.hold_reason,
        supersedes=entry.supersedes,
        priority=priority.NAMES.get(entry.priority, ""),
        design=entry.design,
        scope=entry.scope,
        codex_config=tuple(entry.codex_config),
        legacy_build=(
            entry.mode == "build"
            and not entry.design_required
            and not entry.design
            and not entry.scope
        ),
    )


def _brief(
    entry: store.QueuedDispatch, title: str, summary: str, *, bad: bool
) -> briefs.Brief:
    sev: briefs.Severity = "blocker" if bad else "info"
    item = briefs.BriefInput(entry.division, title, summary, sev, Path(entry.repo).name)
    return briefs.add_brief(item)


def _brief_long_waits(queue: tuple[store.QueuedDispatch, ...], now: float) -> None:
    for entry in queue:
        waited = now - entry.queued_at
        if entry.wait_briefed or waited <= LONG_WAIT_S:
            continue
        _ = briefs.wake_brief(
            _brief(
                entry,
                f"Dispatch {entry.id} queued {waited / 60:.0f} min",
                f"{entry.mode} for {entry.repo} is still waiting: {entry.reason}. "
                f"Cancel with: agent-ops dispatch-queue cancel {entry.id}",
                bad=False,
            )
        )
        store.mark(entry.id, wait_briefed=True)


def _brief_stale(entry: store.QueuedDispatch, now: float) -> None:
    if entry.stale_briefed or not entry.stale(now):
        return
    _ = _brief(
        entry,
        f"Queued dispatch {entry.id} launch was interrupted",
        f"pid {entry.launching_pid} never finished launching it; the worker may or "
        "may not run. It will not be relaunched. Check for its pane, then run: "
        f"agent-ops dispatch-queue cancel {entry.id}. Task: {entry.task}",
        bad=True,
    )
    store.mark(entry.id, stale_briefed=True)


def _launch_one(
    entry: store.QueuedDispatch, perm_fn: PermFn, launch: Launch, now: float
) -> str:
    """Mark the entry launching, launch it, and return what happened."""
    if entry.launching_pid:
        _brief_stale(entry, now)
        return "skipped"
    claimed = store.claim(entry.id, os.getpid(), now)
    if claimed is None:
        return "skipped"
    entry = claimed
    if not preempt_admission.dispatch_holds().permits(entry.division, entry.priority):
        store.mark(entry.id, launching_pid=0, launching_at=0.0)
        return "waiting"
    try:
        res = launch(options_for(entry, perm_fn), entry)
    except (OSError, TypeError, ValueError) as exc:
        res = None
        error = str(exc)
    else:
        if res.queued:
            store.mark(entry.id, launching_pid=0, launching_at=0.0)
            return "waiting"
        error = res.error
    with preempt_store.lifecycle_lock():
        if not error and res is not None and res.dispatch_id:
            _ = preempt_store.bind_dispatch_id(entry.id, res.dispatch_id)
        _ = store.remove(entry.id)
    waited = f"after {(now - entry.queued_at) / 60:.0f} min in the queue"
    if error:
        _ = preempt.reconcile_completed(
            now=now, queued_ids_fn=lambda: {e.id for e in store.entries()}
        )
        summary = f"{error} ({waited}). Task: {entry.task}"
        _ = _brief(entry, f"Queued dispatch {entry.id} failed", summary, bad=True)
        return "failed"
    agent = res.agent if res is not None else ""
    _ = _brief(
        entry,
        f"Queued dispatch {entry.id} started",
        f"{agent} started {waited} for {entry.repo} ({entry.mode}).",
        bad=False,
    )
    return "started"


def _gated(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
    """Launch through admission with the dispatching shell's kept settings."""
    environ = {**os.environ, **entry.env}
    return dispatch_gate.dispatch(opts, environ=environ, queued=entry.id)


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
    run = _gated if launch is None else launch
    with _drain_lock() as locked:
        if not locked:
            return DrainResult(skipped_locked=True)
        _ = preempt.reconcile_completed(
            now=moment, queued_ids_fn=lambda: {e.id for e in store.entries()}
        )
        all_queued = store.entries(moment)
        holds = preempt_admission.dispatch_holds()
        bp_cfg = review_backpressure.load_config()
        queue = tuple(e for e in all_queued if holds.permits(e.division, e.priority))
        _brief_long_waits(queue, moment)
        done: dict[str, list[str]] = {"started": [], "failed": []}
        for entry in queue:
            if (
                entry.mode == "build"
                and not review_backpressure.check_backpressure(
                    entry.division, config=bp_cfg
                ).admitted
            ):
                continue
            done.get(_launch_one(entry, perm_fn, run, moment), []).append(entry.id)
        left = len(store.entries())
        return DrainResult(tuple(done["started"]), tuple(done["failed"]), left)
