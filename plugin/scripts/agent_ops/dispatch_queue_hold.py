"""Persist a dispatch waiting for admission and apply any priority hold."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import dispatch_queue_store as store
from agent_ops import dispatch_worker, preempt_admission, priority
from agent_ops.divisions import make_id

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult

ENV_KEPT = ("AGENT_OPS_CODEX_MODELS",)


def check_request(opts: DispatchOptions, repo: Path) -> tuple[str, str]:
    """Refuse invalid build metadata and overlapping work before queue admission."""
    error, base = dispatch_worker.validate_build_metadata(opts, repo)
    return error or dispatch_worker.duplicate_error(opts, repo), base


def hold(
    opts: DispatchOptions,
    target: tuple[Path, Mapping[str, str], int],
    queued: str,
    reason: str,
    *,
    local_ok: bool = True,
) -> DispatchResult:
    repo, env, rank = target
    result = dispatch_worker.DispatchResult(
        "", repo, opts.division, "", "", opts.mode, opts.kind, policy_note=reason
    )
    if queued:
        note = preempt_admission.hold_note(
            reason,
            (queued, repo.name, opts.division, rank, time.time()),
            local_ok=local_ok,
            still_queued=lambda: _still_high(queued),
        )
        return replace(result, policy_note=note, queued=queued)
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
        write_paths=opts.write_paths,
        plan=opts.plan,
        unit=opts.unit,
        design=opts.design,
        scope=opts.scope,
        oversee_scope=opts.oversee_scope,
        design_required=opts.mode == "build",
        codex_config=list(opts.codex_config),
    )
    position = store.enqueue(entry)
    note = preempt_admission.hold_note(
        f"queued {entry.id} at position {position}: {reason}",
        (entry.id, repo.name, division, rank, now),
        local_ok=local_ok,
        still_queued=lambda: _still_high(entry.id),
    )
    return replace(result, division=division, policy_note=note, queued=entry.id)


def _still_high(entry_id: str) -> bool:
    return any(
        entry.id == entry_id and entry.priority == priority.LEVELS["high"]
        for entry in store.entries()
    )
