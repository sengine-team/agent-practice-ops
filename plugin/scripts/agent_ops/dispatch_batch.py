"""Slot accounting and batch worker spawning for ``agent-ops tick``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import claims, herdr_launch, ledger, quota_select, units, worker_models
from agent_ops.commands import make_runner
from agent_ops.runs import log_event
from agent_ops.spawn import Kind, SpawnError, parse_kind
from agent_ops.spawn import spawn as spawn_unit
from agent_ops.tiers import DEFAULT_MODE, Mode, Tier, TierTarget, is_read_only_mode

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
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
            return kind, target.cli_args
    if fallback is not None:
        return quota_select.select_host(fallback)
    return "claude", ()


def active_writable_count(
    repo: Path,
    run_id: str,
    now: float,
    plan_units: units.Units,
    merged: frozenset[str] = frozenset(),
) -> int:
    """Count live writable claims plus pending (still-todo) writable spawns."""
    modes: dict[str, Mode] = {u.id: u.mode for u in plan_units.units}
    statuses = {u.id: u.status for u in plan_units.units}
    active = {c.unit for c in claims.live_claims(repo, run_id, now)}
    folder = units.units_dir(repo, run_id)
    entries = ledger.read(folder) if folder is not None else ()
    for entry in entries:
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
    kind, extra = resolve_target(row.tier, req.tiers, fallback=ctx)
    perm = (
        req.permission_for(row.mode, row.irreversibility)
        if req.permission_for is not None
        else herdr_launch.DEFAULT_PERMISSIONS
    )
    try:
        _ = spawn_unit(
            req.repo,
            req.run_id,
            row.id,
            kind,
            herdr,
            req.git,
            now=req.now,
            extra_args=worker_models.launch_args(
                kind, extra, req.worker_model, req.environ
            ),
            permissions=perm,
            allow_claimed=False,
            allow_host_fallback=req.worker_kind != "codex" and req.worker_model is None,
        )
    except SpawnError as exc:
        log_event("tick-spawn-failed", run=req.run_id, unit=row.id, error=str(exc))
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
