"""Slot accounting and batch worker spawning for ``agent-ops tick``."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import herdr_launch, ledger, quota_select, spawn, units, worker_models
from agent_ops.commands import make_runner
from agent_ops.dispatch_hosts import resolve_target as resolve_target
from agent_ops.dispatch_hosts import route_host as route_host
from agent_ops.dispatch_hosts import tier_args
from agent_ops.dispatch_hosts import unit_host as unit_host
from agent_ops.quota_desks import codex_config_args
from agent_ops.runs import log_event
from agent_ops.spawn import Kind, MissingWorker, SpawnError, latest_spawn, resume
from agent_ops.tiers import DEFAULT_MODE, Mode, Tier, TierTarget, is_read_only_mode

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner

PENDING_SPAWN_WINDOW_S = 180.0


@dataclass(frozen=True)
class BatchSpawn:
    """Inputs for spawning a batch of ready units within slot limits."""

    repo: Path
    run_id: str
    ready: Sequence[units.Unit]
    slots: int
    now: float
    dry_run: bool
    tiers: Mapping[Tier, tuple[TierTarget, ...]] | None
    herdr: Runner | None
    git: Runner
    permission_for: Callable[[str, int], str | herdr_launch.PermSpec] | None = None
    quota_runner: Runner | None = None
    environ: Mapping[str, str] | None = None
    worker_kind: str | None = None
    worker_model: str | None = None
    codex_config: tuple[str, ...] = ()


def active_writable_count(
    folder: Path,
    now: float,
    plan_units: units.Units,
    active_claims: Collection[str],
    merged: frozenset[str] = frozenset(),
) -> int:
    """Count live writable claims plus pending (still-todo) writable spawns."""
    modes: dict[str, Mode] = {u.id: u.mode for u in plan_units.units}
    statuses = {u.id: u.status for u in plan_units.units}
    pending: set[str] = set()
    for entry in ledger.read(folder):
        uid = entry.fields.get("unit")
        if not isinstance(uid, str) or statuses.get(uid) != "todo":
            continue
        if entry.kind in ("claim", "release"):
            pending.discard(uid)
        elif (
            entry.kind in ("spawn", "spawn-resumed")
            and now - entry.time <= PENDING_SPAWN_WINDOW_S
        ):
            pending.add(uid)
    return sum(
        not is_read_only_mode(modes.get(u, DEFAULT_MODE))
        for u in (set(active_claims) | pending) - merged
    )


def _spawn_one(req: BatchSpawn, row: units.Unit, herdr: Runner) -> bool:
    ctx = quota_select.SelectContext(
        task=row.mode,
        role=row.mode,
        default_kind="claude",
        explicit_kind=req.worker_kind,
        environ=req.environ,
        herdr=herdr,
        quota_runner=req.quota_runner,
    )
    perm = (
        req.permission_for(row.mode, row.irreversibility)
        if req.permission_for is not None
        else herdr_launch.DEFAULT_PERMISSIONS
    )
    try:
        pinned = _worker_pin(req, row)
        kind, extra = pinned or resolve_target(
            row.tier, req.tiers, fallback=ctx, model=req.worker_model
        )
        if pinned is None:
            extra = worker_models.launch_args(
                kind, extra, req.worker_model, req.environ
            )
        if kind == "codex":
            extra = codex_config_args(kind, extra, req.codex_config)
        _ = spawn.spawn(
            req.repo,
            req.run_id,
            row.id,
            kind,
            herdr,
            req.git,
            now=req.now,
            extra_args=extra,
            permissions=perm,
            allow_claimed=False,
            allow_host_fallback=(
                pinned is None
                and req.worker_kind != "codex"
                and req.worker_model is None
                and not (kind == "codex" and req.codex_config)
            ),
        )
    except (
        SpawnError,
        quota_select.OverrideError,
        worker_models.WorkerPolicyError,
    ) as exc:
        tag = "pending" if isinstance(exc, spawn.SpawnPending) else "failed"
        log_event(f"tick-spawn-{tag}", run=req.run_id, unit=row.id, error=str(exc))
        logging.getLogger(__name__).warning(
            "Tick %s unit %s: %s", req.run_id, row.id, exc
        )
        return False
    return True


def _worker_pin(
    req: BatchSpawn, row: units.Unit
) -> tuple[Kind, tuple[str, ...]] | None:
    if not worker_models.codex_pin_applies(req.worker_kind):
        return None if req.worker_kind else quota_select.active_override(row.mode)
    tier = (req.tiers or {}).get(row.tier, ())
    args = next((t.cli_args for t in tier if t.kind == "codex"), ())
    model = req.worker_model if req.worker_kind == "codex" else None
    model = model or worker_models.cli_model("codex", args)
    model = model or worker_models.DEFAULT_CODEX_MODELS
    return "codex", tier_args("codex", worker_models.launch_args("codex", args, model))


def _recover(req: BatchSpawn, unit: str, herdr: Runner) -> tuple[bool, bool] | None:
    """For a held pane, return whether prompted and whether it still needs a slot."""
    folder = units.units_dir(req.repo, req.run_id)
    latest = latest_spawn(folder, unit) if folder is not None else None
    if latest is None or latest.fields.get("prompted") is not False:
        return None
    needs_slot = (
        not latest.fields.get("generation")
        and req.now - latest.time > PENDING_SPAWN_WINDOW_S
    )
    try:
        result = resume((req.repo, req.run_id, unit), herdr, now=req.now, verify=True)
    except MissingWorker:
        return None
    except (SpawnError, worker_models.WorkerPolicyError) as exc:
        logging.getLogger(__name__).warning(
            "Tick %s unit %s: %s", req.run_id, unit, exc
        )
        return False, needs_slot
    return not result.prompt_error, needs_slot


def spawn_ready(req: BatchSpawn) -> tuple[str, ...]:
    """Spawn ready units up to ``req.slots`` writable workers (read-only exempt)."""
    herdr = req.herdr or make_runner("herdr")
    spawned: list[str] = []
    remaining = req.slots
    for row in req.ready:
        writable = not is_read_only_mode(row.mode)
        recovered = None if req.dry_run else _recover(req, row.id, herdr)
        if recovered is not None:
            prompted, needs_slot = recovered
            remaining -= int(writable and needs_slot)
            spawned.extend((row.id,) if prompted else ())
        elif (not writable or remaining > 0) and (
            req.dry_run or _spawn_one(req, row, herdr)
        ):
            remaining -= int(writable)
            spawned.append(row.id)
    return tuple(spawned)
