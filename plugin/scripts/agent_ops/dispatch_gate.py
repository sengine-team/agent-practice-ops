"""Admit a new dispatch by local RAM, offload it, or hold it in the queue."""

from __future__ import annotations

import argparse
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import admission, dispatch_offload, dispatch_worker, offload, priority
from agent_ops import dispatch_queue_store as store
from agent_ops.divisions import load_divisions, make_id
from agent_ops.divisions_match import resolve_division

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult
    from agent_ops.divisions import Division

ENV_KEPT = ("AGENT_OPS_CODEX_MODELS",)
MEMINFO = Path("/proc/meminfo")
NO_HOST = "no eligible offload host"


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
    _ = cmd.add_argument("--supersedes", metavar="DISPATCH_ID", help="replace overlap")
    _ = cmd.add_argument(
        "--priority",
        choices=tuple(priority.LEVELS),
        default="",
        help="queue priority (default: from config or division)",
    )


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
        ram = self.verdict.reason()
        if self.waiting:
            return f"{self.waiting} older dispatch(es) waiting; {ram}"
        return ram


def check(
    local_only: bool, host_file: Path, *, queued: bool, now: float, rank: int = 1
) -> Gate:
    """Admit by RAM only, never by worker count; stamp an admitted launch under the lock.

    Only a dispatch that would launch here waits behind queued work of the same
    or higher aged priority; an auto dispatch short of local RAM may offload.
    """
    limits = admission.load_limits(host_file)
    available = admission.mem_available_gib(MEMINFO)
    ahead = () if queued else store.entries()
    waiting = sum(
        1 for e in ahead if not e.launching_pid and store.aged(e, now) <= rank
    )
    seen: list[admission.Verdict] = []

    def admit(pending: int) -> bool:
        seen.append(admission.decide(limits, available, pending))
        return seen[-1].admitted and not waiting

    stamped = store.reserve_launch(now, limits.pending_window_s, admit)
    verdict = seen[-1]
    hold = (local_only or verdict.admitted) and (bool(waiting) or not verdict.admitted)
    stamp = now if stamped else None
    return Gate(verdict.admitted, hold, verdict, limits, waiting, stamp)


def _bypass(opts: DispatchOptions, machine: str) -> bool:
    """Interactive, release, dry-run, and named-host dispatches skip the queue."""
    return (
        opts.dry_run
        or opts.interactive
        or opts.mode == "release"
        or machine not in {"local", "auto"}
    )


def dispatch(
    opts: DispatchOptions,
    *,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
    queued: str = "",
) -> DispatchResult:
    """Launch locally when RAM allows, else on an offload host, else queue.

    ``queued`` names the queue entry being drained; a drained entry that still
    cannot start comes back with ``queued`` set and is not queued again.
    """
    repo = dispatch_worker.resolve_repo(opts.repo)
    if error := dispatch_worker.duplicate_error(opts, repo):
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
    job = (opts.task, opts.mode, repo)
    machine = dispatch_offload.launch_machine(opts.machine, opts.interactive, job)[0]
    if _bypass(opts, machine):
        return dispatch_worker.dispatch_worker(opts, runner=runner, environ=environ)
    env = os.environ if environ is None else environ
    known = load_divisions()
    division = opts.division or _division(opts, repo, (runner, env), known)
    now = time.time()
    rank = _rank(opts, repo, division, known)
    gate = check(
        machine == "local", offload.host_file(), queued=bool(queued), now=now, rank=rank
    )
    reason = gate.reason()
    if not gate.hold:
        placed = opts if gate.local_ok else replace(opts, machine=offload.OFFLOAD_ONLY)
        fallback_local = gate.local_ok and machine != "local"
        res, fallback_note = _launch(
            placed, gate.stamp, runner, environ, fallback_local=fallback_local
        )
        if not res.error.startswith(NO_HOST):
            lead = f"{reason}; {fallback_note}" if fallback_note else reason
            return replace(res, policy_note=f"{lead}\n{res.policy_note}".strip())
        reason = f"{reason}; {res.error}"
    held = replace(opts, division=division)
    return _hold(held, (repo, env, rank), queued, reason)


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
    owner = resolve_division(repo, known)
    return dispatch_worker.dispatch_division(opts, owner, herdr, env).name


def _hold(
    opts: DispatchOptions,
    target: tuple[Path, Mapping[str, str], int],
    queued: str,
    reason: str,
) -> DispatchResult:
    repo, env, rank = target
    result = dispatch_worker.DispatchResult(
        "", repo, opts.division, "", "", opts.mode, opts.kind, policy_note=reason
    )
    if queued:
        return replace(result, queued=queued)
    division = opts.division
    now = time.time()
    entry = store.QueuedDispatch(
        id=make_id("q", now),
        queued_at=now,
        repo=str(repo),
        task=opts.task,
        mode=opts.mode,
        division=division,
        kind=opts.kind,
        name=opts.name,
        model=opts.model or "",
        strength=opts.strength,
        effort=opts.effort,
        machine=opts.machine,
        workload=opts.workload,
        gpu=opts.gpu,
        profile=opts.profile,
        permissions=opts.permissions_override,
        reason=reason,
        env={key: env[key] for key in ENV_KEPT if key in env},
        priority=rank,
        hold_reason=opts.hold_reason,
        supersedes=opts.supersedes,
    )
    position = store.enqueue(entry)
    note = f"queued {entry.id} at position {position}: {reason}"
    return replace(result, division=division, policy_note=note, queued=entry.id)
