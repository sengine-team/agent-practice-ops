"""Dispatch gate checks."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from agent_ops import (
    admission,
    dispatch_worker,
    preempt_admission,
    priority,
)
from agent_ops import dispatch_queue_store as store

MEMINFO = Path("/proc/meminfo")


def _hold_reason(raw: str) -> str:
    if reason := raw.strip():
        return reason
    raise argparse.ArgumentTypeError("provide a nonempty hold reason")


def add_flags(cmd: argparse.ArgumentParser) -> None:
    """Register dispatch options that affect admission."""
    dispatch_worker.add_release_flags(cmd)
    _ = cmd.add_argument(
        "--hold",
        type=_hold_reason,
        metavar="REASON",
        help="hold the merge for lead review",
    )
    _ = cmd.add_argument(
        "--supersedes",
        action="append",
        default=[],
        metavar="DISPATCH_ID",
        help="replace an overlapping dispatch (repeat for each overlap)",
    )
    _ = cmd.add_argument(
        "--priority",
        choices=tuple(priority.LEVELS),
        default="",
        help="queue priority (default: from config or division)",
    )
    dispatch_worker.add_build_flags(cmd)


@dataclass(frozen=True)
class Gate:
    """One admission answer: may the local host take it, and must it queue now."""

    local_ok: bool
    hold: bool
    verdict: admission.Verdict
    limits: admission.AdmissionLimits
    waiting: int = 0
    stamp: float | None = None

    def reason(self) -> str:
        """Explain the hold or the offload in one line."""
        prefix = f"{self.waiting} older dispatch(es) waiting; " if self.waiting else ""
        return prefix + self.verdict.reason()


def check(
    local_only: bool, host_file: Path, *, queued: bool, now: float, rank: int = 1
) -> Gate:
    """Admit by RAM only, never by worker count; stamp an admitted launch under the lock.

    Only a dispatch that would launch here waits behind queued work of the same
    or higher aged priority; an auto dispatch short of local RAM may offload.
    """
    limits = admission.load_limits(host_file)
    available = admission.mem_available_gib(MEMINFO)
    holds = None if queued else preempt_admission.dispatch_holds()
    waiting = 0
    seen: list[admission.Verdict] = []

    def admit(pending: int, queue: list[store.QueuedDispatch]) -> bool:
        nonlocal waiting
        if holds is not None:
            waiting = sum(
                1
                for e in queue
                if not e.launching_pid
                and store.aged(e, now) <= rank
                and holds.permits(e.division, e.priority)
            )
        seen.append(admission.decide(limits, available, pending))
        return seen[-1].admitted and not waiting

    stamped = store.reserve_in_order(now, limits.pending_window_s, admit)
    verdict = seen[-1]
    hold = (local_only or verdict.admitted) and (bool(waiting) or not verdict.admitted)
    stamp = now if stamped else None
    return Gate(verdict.admitted, hold, verdict, limits, waiting, stamp)
