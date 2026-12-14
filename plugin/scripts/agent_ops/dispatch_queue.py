"""Launch queued dispatches first in, first out, and list or cancel them."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import briefs, dispatch_gate, dispatch_worker, priority
from agent_ops import dispatch_queue_store as store
from agent_ops.division_pause import paused as paused_divisions
from agent_ops.divisions import state_path

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Generator

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult, herdr_launch

    PermFn = Callable[[str, int, str | None], herdr_launch.PermSpec]
    Launch = Callable[[DispatchOptions, store.QueuedDispatch], DispatchResult]

LONG_WAIT_S = 30 * 60.0


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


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
    )


def _brief(entry: store.QueuedDispatch, title: str, summary: str, *, bad: bool) -> None:
    _ = briefs.add_brief(
        briefs.BriefInput(
            division=entry.division,
            title=title,
            summary=summary,
            severity="blocker" if bad else "info",
            repo=Path(entry.repo).name,
        )
    )


def _brief_long_waits(queue: tuple[store.QueuedDispatch, ...], now: float) -> None:
    for entry in queue:
        waited = now - entry.queued_at
        if entry.wait_briefed or waited <= LONG_WAIT_S:
            continue
        _brief(
            entry,
            f"Dispatch {entry.id} queued {waited / 60:.0f} min",
            f"{entry.mode} for {entry.repo} is still waiting: {entry.reason}. "
            f"Cancel with: agent-ops dispatch-queue cancel {entry.id}",
            bad=False,
        )
        store.mark(entry.id, wait_briefed=True)


def _brief_stale(entry: store.QueuedDispatch, now: float) -> None:
    if entry.stale_briefed or not entry.stale(now):
        return
    _brief(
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
    if store.claim(entry.id, os.getpid(), now) is None:
        return "skipped"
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
    _ = store.remove(entry.id)
    waited = f"after {(now - entry.queued_at) / 60:.0f} min in the queue"
    if error:
        summary = f"{error} ({waited}). Task: {entry.task}"
        _brief(entry, f"Queued dispatch {entry.id} failed", summary, bad=True)
        return "failed"
    agent = res.agent if res is not None else ""
    _brief(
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


def drain(
    perm_fn: PermFn, *, now: float | None = None, launch: Launch | None = None
) -> DrainResult:
    """Try each entry in order; skip launching ones and brief stale marks once."""
    moment = time.time() if now is None else now
    run = _gated if launch is None else launch
    with _drain_lock() as locked:
        if not locked:
            return DrainResult(skipped_locked=True)
        held = paused_divisions()
        queue = tuple(e for e in store.entries(moment) if e.division not in held)
        _brief_long_waits(queue, moment)
        done: dict[str, list[str]] = {"started": [], "failed": []}
        for entry in queue:
            done.get(_launch_one(entry, perm_fn, run, moment), []).append(entry.id)
        left = len(store.entries())
        return DrainResult(tuple(done["started"]), tuple(done["failed"]), left)


def list_lines(now: float) -> list[str]:
    """One line per queued dispatch, oldest first."""
    queue = store.entries(now)
    if not queue:
        return ["Dispatch queue is empty."]
    return [
        f"{pos}. {e.id} [{priority.NAMES.get(store.aged(e, now), '?')}] "
        f"{_launch_state(e, now)}"
        f"waited {(now - e.queued_at) / 60:.0f} min "
        f"{e.mode} {Path(e.repo).name} [division: {e.division}]"
        f"{f' name={e.name}' if e.name else ''}{f' kind={e.kind}' if e.kind else ''}: "
        f"{e.reason}"
        for pos, e in enumerate(queue, start=1)
    ]


def _launch_state(entry: store.QueuedDispatch, now: float) -> str:
    if not entry.launching_pid:
        return ""
    state = "interrupted launch" if entry.stale(now) else "launching"
    return f"({state}, pid {entry.launching_pid}) "


def register(commands: _SubParsers) -> None:
    """Register ``agent-ops dispatch-queue {list,cancel,drain}``."""
    cmd = commands.add_parser(
        "dispatch-queue", help="list, cancel, or drain queued dispatches"
    )
    sub = cmd.add_subparsers(dest="queue_cmd", required=True)
    listed = sub.add_parser("list", help="show queued dispatches and wait times")
    _ = listed.add_argument("--json", action="store_true", dest="json_out")
    cancel = sub.add_parser("cancel", help="drop one queued dispatch")
    _ = cancel.add_argument("entry_id", help="queue id such as q-20261213-1500-a1b2")
    _ = sub.add_parser("drain", help="start queued dispatches that now fit")


def cmd_args(args: argparse.Namespace, perm_fn: PermFn) -> int:
    """Run one ``dispatch-queue`` subcommand."""
    action = str(getattr(args, "queue_cmd", ""))
    now = time.time()
    if action == "cancel":
        entry_id = str(getattr(args, "entry_id", ""))
        found = store.remove(entry_id, keep_live=True)
        if found is None:
            _ = sys.stderr.write(f"agent-ops: no queued dispatch {entry_id}\n")
            return 1
        if found.launching_pid and not found.stale(now):
            _ = sys.stderr.write(
                f"agent-ops: {entry_id} is launching now (pid {found.launching_pid}); "
                "not cancelled. If its worker starts, stop that worker instead.\n"
            )
            return 1
        _ = sys.stdout.write(f"cancelled {entry_id}\n")
        return 0
    if action == "drain":
        res = drain(perm_fn, now=now)
        _ = sys.stdout.write(
            "drain already running; skipped\n"
            if res.skipped_locked
            else f"started={len(res.started)} failed={len(res.failed)} waiting={res.waiting}\n"
        )
        return 0
    if getattr(args, "json_out", False):
        rows = [asdict(e) for e in store.entries(now)]
        _ = sys.stdout.write(json.dumps(rows, indent=2) + "\n")
        return 0
    _ = sys.stdout.write("\n".join(list_lines(now)) + "\n")
    return 0
