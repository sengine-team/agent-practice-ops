"""Admit a new dispatch by local RAM, offload it, or hold it in the queue."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, TypedDict, Unpack

from agent_ops import (
    dispatch_offload,
    dispatch_queue_hold,
    dispatch_worker,
    offload,
    preempt_admission,
    priority,
    review_backpressure,
)
from agent_ops import dispatch_queue_store as store
from agent_ops.divisions import load_divisions
from agent_ops.divisions_match import resolve_division

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_queue_release import Release
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult
    from agent_ops.divisions import Division

from agent_ops.dispatch_gate_checks import MEMINFO as MEMINFO
from agent_ops.dispatch_gate_checks import Gate as Gate
from agent_ops.dispatch_gate_checks import add_flags as add_flags
from agent_ops.dispatch_gate_checks import check as check

NO_HOST = "no eligible offload host"


def _bypass(opts: DispatchOptions, machine: str) -> bool:
    """Interactive, release, dry-run, and named-host dispatches skip the queue."""
    return (
        opts.dry_run
        or opts.interactive
        or opts.mode == "release"
        or machine not in {"local", "auto"}
    )


@dataclass
class ReviewSlots:
    """Account for same-division launches that may not have published a worktree yet."""

    starting: int
    deferred: bool = False


def _review_hold(opts: DispatchOptions, slots: ReviewSlots | None) -> str:
    if opts.mode != "build":
        return ""
    cfg = review_backpressure.load_config()
    if not cfg.limit_for(opts.division):
        return ""
    bp = review_backpressure.check_backpressure(opts.division, config=cfg)
    if not bp.admitted:
        return bp.reason()
    if slots and bp.counts.total + slots.starting >= bp.limit:
        slots.deferred = True
        return f"waiting for {slots.starting} starting builds in {opts.division} to register"
    return ""


class _QueueAdmission(TypedDict, total=False):
    """Per-launch permissions and reservation callbacks supplied by the queue."""

    release: Release | None
    reserved: Callable[[], None] | None
    slots: ReviewSlots | None


def dispatch(
    opts: DispatchOptions,
    *,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
    queued: str = "",
    **queue: Unpack[_QueueAdmission],
) -> DispatchResult:
    """Launch locally when RAM allows, else on an offload host, else queue.

    ``queued`` names the queue entry being drained; a drained entry that still
    cannot start comes back with ``queued`` set and is not queued again.
    """
    if unknown := queue.keys() - _QueueAdmission.__annotations__.keys():
        raise TypeError(f"Unexpected queue options: {sorted(unknown)}")
    repo = dispatch_worker.resolve_repo(opts.repo)
    error, base = dispatch_queue_hold.check_request(opts, repo)
    if error:
        return dispatch_worker.DispatchResult(
            "", repo, "", "", "", opts.mode, opts.kind, error=error
        )
    if opts.hold_reason and opts.mode not in {"build", "release"}:
        return dispatch_worker.DispatchResult(
            "",
            repo,
            "",
            "",
            "",
            opts.mode,
            opts.kind,
            error="--hold requires build or offloaded release mode",
        )
    opts = replace(opts, design_base=base)
    job = (opts.task, opts.mode, repo)
    machine = dispatch_offload.launch_machine(opts.machine, opts.interactive, job)[0]
    release, slots = queue.get("release"), queue.get("slots")
    if release and _bypass(opts, machine):
        raise ValueError("Single-item release requires normal queue admission")
    if _bypass(opts, machine):
        if queued and (reason := _review_hold(opts, slots)):
            return dispatch_worker.DispatchResult(
                "",
                repo,
                opts.division,
                "",
                "",
                opts.mode,
                opts.kind,
                queued=queued,
                policy_note=reason,
            )
        return dispatch_worker.dispatch_worker(opts, runner=runner, environ=environ)
    return _admit(opts, (repo, machine, queued), runner, environ, queue)


def _admit(
    opts: DispatchOptions,
    request: tuple[Path, str, str],
    runner: Runner | None,
    environ: Mapping[str, str] | None,
    queue: _QueueAdmission,
) -> DispatchResult:
    release, slots = queue.get("release"), queue.get("slots")
    repo, machine, queued = request
    env = os.environ if environ is None else environ
    known = load_divisions()
    division = opts.division or _division(opts, repo, (runner, env), known)
    now = time.time()
    rank = _rank(opts, repo, division, known)
    held = replace(opts, division=division)
    holds = preempt_admission.dispatch_holds()
    permitted = holds.permits(division, rank)
    if release is not None:
        permitted = rank <= holds.cutoff and release.permits(queued, division)
    if not permitted:
        return dispatch_queue_hold.hold(
            held, (repo, env, rank), queued, "held by a work pause"
        )
    if reason := _review_hold(held, slots):
        return dispatch_queue_hold.hold(held, (repo, env, rank), queued, reason)
    gate = check(
        machine == "local", offload.host_file(), queued=bool(queued), now=now, rank=rank
    )
    reason = gate.reason()
    if not gate.hold:
        res, fallback_note = _place_launch(
            opts, gate, (machine, rank), (runner, environ), queue.get("reserved")
        )
        if not res.error.startswith(NO_HOST):
            lead = f"{reason}; {fallback_note}" if fallback_note else reason
            return replace(res, policy_note=f"{lead}\n{res.policy_note}".strip())
        reason = f"{reason}; {res.error}"
    return dispatch_queue_hold.hold(
        held,
        (repo, env, rank),
        queued,
        reason,
        local_ok=gate.local_ok or release is not None,
    )


def _place_launch(
    opts: DispatchOptions,
    gate: Gate,
    placement: tuple[str, int],
    launch: tuple[Runner | None, Mapping[str, str] | None],
    reserved: Callable[[], None] | None,
) -> tuple[DispatchResult, str]:
    machine, rank = placement
    runner, environ = launch
    placed = replace(
        opts,
        priority=priority.NAMES.get(rank, ""),
        machine=opts.machine if gate.local_ok else offload.OFFLOAD_ONLY,
    )
    if reserved is not None and gate.stamp is not None:
        reserved()
    fallback_local = gate.local_ok and machine != "local"
    return _launch(placed, gate.stamp, runner, environ, fallback_local=fallback_local)


def _rank(
    opts: DispatchOptions, repo: Path, division: str, known: Mapping[str, Division]
) -> int:
    if opts.priority in priority.LEVELS:
        return priority.LEVELS[opts.priority]
    parents = {name: div.parent for name, div in known.items()}
    return priority.rank_for(repo.name, division, priority.load_table(), parents)


def _launch(
    opts: DispatchOptions,
    stamp: float | None,
    runner: Runner | None,
    environ: Mapping[str, str] | None,
    *,
    fallback_local: bool = False,
) -> tuple[DispatchResult, str]:
    """Launch, falling back to local when auto has no eligible host and local fits."""
    fallback_note = ""
    try:
        res = dispatch_worker.dispatch_worker(opts, runner=runner, environ=environ)
        if fallback_local and res.error.startswith(NO_HOST):
            fallback_note = f"offload fallback to local ({res.error})"
            res = dispatch_worker.dispatch_worker(
                replace(opts, machine="local"), runner=runner, environ=environ
            )
    except BaseException:
        if stamp is not None:
            store.drop_launch(stamp)
        raise
    if stamp is not None and (res.error or res.machine != "local"):
        store.drop_launch(stamp)
    return res, fallback_note


def _division(
    opts: DispatchOptions,
    repo: Path,
    launch: tuple[Runner | None, Mapping[str, str]],
    known: Mapping[str, Division],
) -> str:
    runner, env = launch
    herdr = dispatch_worker.make_runner("herdr") if runner is None else runner
    owner = resolve_division(repo, known, inherit_checkout=True)
    return dispatch_worker.dispatch_division(opts, owner, herdr, env).name
