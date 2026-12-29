"""Dispatch queue launch."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    dispatch_queue_release,
    dispatch_worker,
    dispatch_worktree_store,
    divisions,
    preempt,
    preempt_admission,
    preempt_store,
    priority,
)
from agent_ops import dispatch_queue_store as store

report_unreadable = briefs.report_unreadable

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult, herdr_launch

    PermFn = Callable[[str, int, str | None], herdr_launch.PermSpec]
    Launch = Callable[[DispatchOptions, store.QueuedDispatch], DispatchResult]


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
        write_paths=entry.write_paths,
        plan=entry.plan,
        unit=entry.unit,
        priority=priority.NAMES.get(entry.priority, ""),
        design=entry.design,
        scope=entry.scope,
        oversee_scope=entry.oversee_scope,
        reserved_dispatch=entry.reserved_dispatch,
        codex_config=tuple(entry.codex_config),
        legacy_build=(
            entry.mode == "build"
            and not entry.design_required
            and not entry.design
            and not entry.scope
        ),
    )


def write_brief(
    entry: store.QueuedDispatch, title: str, summary: str, *, bad: bool
) -> briefs.Brief:
    sev: briefs.Severity = "blocker" if bad else "info"
    item = briefs.BriefInput(
        entry.division,
        title,
        summary,
        sev,
        Path(entry.repo).name,
        work="" if bad else "history",
    )
    return briefs.add_brief(item)


def _announce(
    entry: store.QueuedDispatch, title: str, summary: str, *, bad: bool
) -> bool:
    return briefs.file_or_escalate(
        entry.division,
        title,
        lambda: write_brief(entry, title, summary, bad=bad),
        summary,
    )


def _brief_stale(entry: store.QueuedDispatch, now: float) -> None:
    if entry.stale_briefed or not entry.stale(now):
        return
    reserved = (
        f" Reserved dispatch: {entry.reserved_dispatch}."
        if entry.reserved_dispatch
        else ""
    )
    filed = _announce(
        entry,
        f"Queued dispatch {entry.id} launch was interrupted",
        f"pid {entry.launching_pid} never finished launching it; the worker may or "
        "may not run. It will not be relaunched."
        f"{reserved} Check for its pane, then run: "
        f"agent-ops dispatch-queue cancel {entry.id}. Task: {entry.task}",
        bad=True,
    )
    if filed:
        store.mark(entry.id, stale_briefed=True)


def _claim_launch(
    entry: store.QueuedDispatch,
    now: float,
    release: dispatch_queue_release.Release | None,
) -> store.QueuedDispatch | str:
    from agent_ops import merge_holds

    if merge_holds.fenced(entry.reserved_dispatch):
        _mark_fenced(entry, now)
        return "waiting"
    if entry.launching_pid:
        _brief_stale(entry, now)
        return "skipped"
    try:
        dispatch_worktree_store.require_launch_state(entry.division)
    except divisions.StateReadError as exc:
        briefs.report_unreadable(exc)
        return "waiting"
    return store.claim(entry.id, os.getpid(), now, release=release) or "skipped"


def launch_one(
    entry: store.QueuedDispatch,
    perm_fn: PermFn,
    launch: Launch,
    now: float,
    *,
    release: dispatch_queue_release.Release | None = None,
) -> str:
    """Mark the entry launching, launch it, and return what happened."""
    claimed = _claim_launch(entry, now, release)
    if isinstance(claimed, str):
        return claimed
    if not _permitted(claimed, release):
        return _waiting(claimed, now, "held by a work pause or priority cutoff")
    result, error = _run_launch(claimed, perm_fn, launch)
    if result is not None and result.queued:
        return _waiting(claimed, now, result.policy_note)
    if release and (error or result is None or not result.dispatch_id):
        # Release the claim first: a brief that cannot be filed must not keep it.
        store.unclaim_unstarted(claimed.id, os.getpid(), now, result)
        _ = _announce(
            claimed,
            f"Check interrupted single launch {claimed.id}",
            error or "No dispatch ID returned",
            bad=True,
        )
        return "failed"
    _record_launch(claimed, result, error)
    return _announce_launch(
        claimed, now=now, release=release, result=result, error=error
    )


def _mark_fenced(entry: store.QueuedDispatch, now: float) -> None:
    if not entry.launching_pid:
        store.mark(
            entry.id,
            last_reason="reserved dispatch is fenced for retirement",
            last_attempt_at=now,
        )


def _waiting(entry: store.QueuedDispatch, now: float, reason: str) -> str:
    store.mark(
        entry.id,
        launching_pid=0,
        launching_at=0.0,
        last_reason=reason or entry.reason,
        last_attempt_at=now,
    )
    return "waiting"


def _permitted(
    entry: store.QueuedDispatch, release: dispatch_queue_release.Release | None
) -> bool:
    holds = preempt_admission.dispatch_holds()
    permitted = holds.permits(entry.division, entry.priority)
    if release:
        return (
            entry == release.entry
            and entry.priority <= holds.cutoff
            and release.permits(entry.id, entry.division)
        )
    return permitted


def _run_launch(
    entry: store.QueuedDispatch, perm_fn: PermFn, launch: Launch
) -> tuple[DispatchResult | None, str]:
    try:
        result = launch(options_for(entry, perm_fn), entry)
    except divisions.StateReadError as exc:
        briefs.report_unreadable(exc)
        return None, str(exc)
    except (OSError, TypeError, ValueError) as exc:
        return None, str(exc)
    return result, result.error


def _record_launch(
    entry: store.QueuedDispatch, result: DispatchResult | None, error: str
) -> None:
    with preempt_store.lifecycle_lock():
        if not error and result is not None and result.dispatch_id:
            _ = preempt_store.bind_dispatch_id(entry.id, result.dispatch_id)
        _ = store.remove(entry.id)


def _announce_launch(
    entry: store.QueuedDispatch,
    *,
    now: float,
    release: dispatch_queue_release.Release | None,
    result: DispatchResult | None,
    error: str,
) -> str:
    waited = f"after {(now - entry.queued_at) / 60:.0f} min in the queue"
    if error:
        _announce_failure(entry, now, error, waited)
        return "failed"
    if release:
        waited += f" under {release.decision}"
    agent = result.agent if result is not None else ""
    _ = _announce(
        entry,
        f"Queued dispatch {entry.id} started",
        f"{agent} started {waited} for {entry.repo} ({entry.mode}).",
        bad=False,
    )
    return "started"


def _announce_failure(
    entry: store.QueuedDispatch, now: float, error: str, waited: str
) -> None:
    summary = f"{error} ({waited}). Task: {entry.task}"
    # The entry is already gone, so this brief is filed before anything can raise.
    _ = _announce(entry, f"Queued dispatch {entry.id} failed", summary, bad=True)
    try:
        _ = preempt.reconcile_completed(
            now=now, queued_ids_fn=lambda: {e.id for e in store.entries()}
        )
    except divisions.StateReadError as exc:
        briefs.report_unreadable(exc)
