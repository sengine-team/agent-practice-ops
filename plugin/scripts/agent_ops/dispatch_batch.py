"""Slot accounting and batch worker spawning for ``agent-ops tick``."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import herdr_launch, ledger, quota_select, units, worker_models
from agent_ops.commands import make_runner
from agent_ops.runs import log_event
from agent_ops.spawn import Kind, SpawnError, parse_kind
from agent_ops.spawn import spawn as spawn_unit
from agent_ops.tiers import DEFAULT_MODE, Mode, Tier, TierTarget, is_read_only_mode

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.declare import Run

PENDING_SPAWN_WINDOW_S = 180.0


def unit_host(
    run: Run,
    kind: str | None,
    role: str,
    environ: Mapping[str, str],
    herdr: Runner,
) -> tuple[Kind, tuple[str, ...], bool] | None:
    """Resolve a new unit launch from its one-off kind, override, or run settings."""
    if not kind and (pinned := quota_select.active_override(role)):
        return (*pinned, False)
    picked = quota_select.resolve_spawn_host(
        kind or run.worker_kind, role, environ, herdr
    )
    if picked is None:
        return None
    chosen, extra = picked
    model = run.worker_model if chosen == run.worker_kind else None
    allow_fallback = model is None and (kind is not None or run.worker_kind != "codex")
    return (
        chosen,
        worker_models.launch_args(chosen, extra, model, environ),
        allow_fallback,
    )


def route_host(
    run: Run, environ: Mapping[str, str], herdr: Runner
) -> tuple[Kind, tuple[str, ...], bool]:
    """Resolve a new route session under the effective quota policy."""
    if pinned := quota_select.active_override("route"):
        return (*pinned, False)
    kind, extra = quota_select.pick_oversee(
        "route", run.worker_kind, environ=environ, herdr=herdr
    )
    if run.worker_model:
        return (
            kind,
            worker_models.launch_args(kind, extra, run.worker_model, environ),
            False,
        )
    return kind, extra, True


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


def _tier_args(kind: Kind, args: tuple[str, ...]) -> tuple[str, ...]:
    if kind != "grok":
        return args
    model = worker_models.cli_model(kind, args)
    model_flag, default_model, *effort = quota_select.model_args_for(kind, model)
    if model is None:
        args = (model_flag, default_model, *args)
    if any(arg.partition("=")[0] in ("--reasoning-effort", "--effort") for arg in args):
        return args
    return (*args, *effort)


def resolve_target(
    tier: Tier,
    tiers: Mapping[Tier, tuple[TierTarget, ...]] | None,
    *,
    fallback: quota_select.SelectContext | None = None,
) -> tuple[Kind, tuple[str, ...]]:
    """Use compatible tier flags, or resolve the host from the selection context."""
    explicit = parse_kind(fallback.explicit_kind or "") if fallback else None
    for target in (tiers or {}).get(tier, ()):
        kind = parse_kind(target.kind)
        if kind is not None and explicit in (None, kind):
            return kind, _tier_args(kind, target.cli_args)
    if fallback is not None:
        return quota_select.select_host(fallback)
    return "claude", ()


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
    active = set(active_claims)
    for entry in ledger.read(folder):
        uid = entry.fields.get("unit")
        if (
            entry.kind == "spawn"
            and isinstance(uid, str)
            and statuses.get(uid) == "todo"
            and now - entry.time <= PENDING_SPAWN_WINDOW_S
        ):
            active.add(uid)
    return sum(
        not is_read_only_mode(modes.get(u, DEFAULT_MODE)) for u in active - merged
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
        pinned = quota_select.active_override(row.mode)
        kind, extra = pinned or resolve_target(row.tier, req.tiers, fallback=ctx)
        if pinned is None:
            extra = worker_models.launch_args(
                kind, extra, req.worker_model, req.environ
            )
        _ = spawn_unit(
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
            ),
        )
    except (SpawnError, quota_select.OverrideError) as exc:
        log_event("tick-spawn-failed", run=req.run_id, unit=row.id, error=str(exc))
        logging.getLogger(__name__).warning(
            "Tick %s unit %s: %s", req.run_id, row.id, exc
        )
        return False
    return True


def spawn_ready(req: BatchSpawn) -> tuple[str, ...]:
    """Spawn ready units up to ``req.slots`` writable workers (read-only exempt)."""
    herdr = req.herdr or make_runner("herdr")
    spawned: list[str] = []
    remaining = req.slots
    for row in req.ready:
        writable = not is_read_only_mode(row.mode)
        if writable and remaining <= 0:
            continue
        if req.dry_run or _spawn_one(req, row, herdr):
            remaining -= int(writable)
            spawned.append(row.id)
    return tuple(spawned)
