"""CLI subcommands for listing, cancelling, reprioritizing, and draining queued dispatches."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent_ops import dispatch_queue_store as store
from agent_ops import preempt, preempt_admission, priority

if TYPE_CHECKING:
    import argparse

    from agent_ops.dispatch_queue import PermFn


class _SubParsers(Protocol):
    def add_parser(self, name: str, *, help: str = ...) -> argparse.ArgumentParser: ...


def mark_fenced(entry: store.QueuedDispatch, now: float) -> None:
    if not entry.launching_pid:
        store.mark(
            entry.id,
            last_reason="reserved dispatch is fenced for retirement",
            last_attempt_at=now,
        )


def waiting(entry: store.QueuedDispatch, now: float, reason: str) -> str:
    store.mark(
        entry.id,
        launching_pid=0,
        launching_at=0.0,
        last_reason=reason or entry.reason,
        last_attempt_at=now,
    )
    return "waiting"


def _launch_state(entry: store.QueuedDispatch, now: float) -> str:
    if not entry.launching_pid:
        return ""
    state = "interrupted launch" if entry.stale(now) else "launching"
    return f"({state}, pid {entry.launching_pid}) "


def _listed(now: float) -> list[tuple[store.QueuedDispatch, str]]:
    holds = preempt_admission.dispatch_holds()
    return [
        (
            e,
            "division paused"
            if e.division in holds.owner_paused
            else "held by priority cutoff"
            if e.priority > holds.cutoff
            else e.wait_reason,
        )
        for e in store.entries(now)
    ]


def list_lines(now: float) -> list[str]:
    """One line per queued dispatch, oldest first."""
    queue = _listed(now)
    if not queue:
        return ["Dispatch queue is empty."]
    return [
        f"{pos}. {e.id} [{priority.NAMES.get(store.aged(e, now), '?')}] "
        f"{_launch_state(e, now)}"
        f"waited {(now - e.queued_at) / 60:.0f} min "
        f"{e.mode} {Path(e.repo).name} [division: {e.division}]"
        f"{f' name={e.name}' if e.name else ''}{f' kind={e.kind}' if e.kind else ''}: "
        f"{reason}"
        f"{f' (last checked {max(0, now - e.last_attempt_at):.0f}s ago)' if e.last_attempt_at else ''}"
        for pos, (e, reason) in enumerate(queue, start=1)
    ]


def register(commands: _SubParsers) -> None:
    """Register ``agent-ops dispatch-queue {list,cancel,drain,priority}``."""
    cmd = commands.add_parser(
        "dispatch-queue", help="list, cancel, or drain queued dispatches"
    )
    sub = cmd.add_subparsers(dest="queue_cmd", required=True)
    listed = sub.add_parser("list", help="show queued dispatches and wait times")
    _ = listed.add_argument("--json", action="store_true", dest="json_out")
    cancel = sub.add_parser("cancel", help="drop one queued dispatch")
    _ = cancel.add_argument("entry_id", help="queue id such as q-20261213-1500-a1b2")
    _ = sub.add_parser("drain", help="start queued dispatches that now fit")
    one = sub.add_parser(
        "release-one",
        help="preview the exact owner answer or start just this paused item",
    )
    _ = one.add_argument("entry_id")
    _ = one.add_argument(
        "--decision",
        help="Omit to preview. Claiming the row consumes this owner answer even if launch fails.",
    )
    prio = sub.add_parser("priority", help="change one queued dispatch's priority")
    _ = prio.add_argument("entry_id", help="queue id such as q-20261213-1500-a1b2")
    _ = prio.add_argument("level", choices=tuple(priority.LEVELS), help="new priority")


def _cmd_cancel(entry_id: str, now: float) -> int:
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
    _ = preempt.reconcile_completed(
        now=now, queued_ids_fn=lambda: {e.id for e in store.entries()}
    )
    _ = sys.stdout.write(f"cancelled {entry_id}\n")
    return 0


def _set_priority(args: argparse.Namespace, now: float) -> int:
    entry_id = str(getattr(args, "entry_id", ""))
    level = str(getattr(args, "level", ""))
    if not store.set_priority(entry_id, priority.LEVELS[level]):
        _ = sys.stderr.write(f"agent-ops: no queued dispatch {entry_id}\n")
        return 1
    if priority.LEVELS[level] > priority.LEVELS["high"]:
        _ = preempt.resume_preempted(trigger_id=entry_id, now=now)
    _ = sys.stdout.write(f"priority {entry_id} -> {level}\n")
    return 0


def cmd_args(args: argparse.Namespace, perm_fn: PermFn) -> int:
    """Run one ``dispatch-queue`` subcommand."""
    action = str(getattr(args, "queue_cmd", ""))
    now = time.time()
    if action == "release-one":
        from agent_ops.dispatch_queue import release_one

        try:
            print(release_one(str(args.entry_id), str(args.decision or ""), perm_fn))
        except (OSError, ValueError) as error:
            _ = sys.stderr.write(f"agent-ops: {error}\n")
            return 1
        return 0
    if action == "cancel":
        return _cmd_cancel(str(getattr(args, "entry_id", "")), now)
    if action == "priority":
        return _set_priority(args, now)
    if action == "drain":
        from agent_ops.dispatch_queue import drain

        res = drain(perm_fn, now=now)
        msg = (
            "drain already running; skipped\n"
            if res.skipped_locked
            else f"started={len(res.started)} failed={len(res.failed)} waiting={res.waiting}\n"
        )
        _ = sys.stdout.write(msg)
        return 0
    out = (
        json.dumps(
            [{**asdict(e), "wait_reason": reason} for e, reason in _listed(now)],
            indent=2,
        )
        if getattr(args, "json_out", False)
        else "\n".join(list_lines(now))
    )
    _ = sys.stdout.write(out + "\n")
    return 0
