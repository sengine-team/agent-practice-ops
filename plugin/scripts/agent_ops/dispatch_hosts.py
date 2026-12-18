"""Choose the provider and model for a run unit or route session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import quota_select, worker_models
from agent_ops.spawn import Kind, parse_kind

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner
    from agent_ops.declare import Run
    from agent_ops.tiers import Tier, TierTarget


def unit_host(
    run: Run,
    kind: str | None,
    role: str,
    environ: Mapping[str, str],
    herdr: Runner,
) -> tuple[Kind, tuple[str, ...], bool] | None:
    """Resolve a new unit launch from its one-off kind, override, or run settings."""
    requested = kind or run.worker_kind
    if worker_models.codex_pin_applies(requested):
        return _codex_run_host(run)
    if not requested and (pinned := quota_select.active_override(role)):
        return _with_run_config(run, (*pinned, False))
    picked = quota_select.resolve_spawn_host(requested, role, environ, herdr)
    if picked is None:
        return None
    chosen, extra = picked
    model = run.worker_model if chosen == run.worker_kind else None
    allow_fallback = model is None and (kind is not None or run.worker_kind != "codex")
    return _with_run_config(
        run,
        (
            chosen,
            quota_select.model_args_for(chosen, model, role=role)
            if model
            else worker_models.launch_args(
                chosen, extra, None, environ, default_effort=quota_select.worker_effort
            ),
            allow_fallback,
        ),
    )


def route_host(
    run: Run, environ: Mapping[str, str], _herdr: Runner
) -> tuple[Kind, tuple[str, ...], bool]:
    """Resolve a new route session under the effective quota policy."""
    if worker_models.codex_workers_only():
        return _codex_run_host(run)
    if pinned := quota_select.active_override("route"):
        return _with_run_config(run, (*pinned, False))
    kind, extra = quota_select.oversee_host("route", run.worker_kind)
    if run.worker_model:
        return _with_run_config(
            run,
            (
                kind,
                worker_models.launch_args(kind, extra, run.worker_model, environ),
                False,
            ),
        )
    return _with_run_config(run, (kind, extra, True))


def _codex_run_host(run: Run) -> tuple[Kind, tuple[str, ...], bool]:
    model = run.worker_model if run.worker_kind == "codex" else None
    args = quota_select.model_args_for("codex", model)
    return (
        "codex",
        worker_models.codex_config_args("codex", args, run.codex_config),
        False,
    )


def _with_run_config(
    run: Run, host: tuple[Kind, tuple[str, ...], bool]
) -> tuple[Kind, tuple[str, ...], bool]:
    """Add the run's Codex overrides to a codex launch; other hosts launch unchanged."""
    kind, args, _fallback = host
    if kind != "codex" or not run.codex_config:
        return host
    return kind, worker_models.codex_config_args(kind, args, run.codex_config), False


def tier_args(kind: Kind, args: tuple[str, ...]) -> tuple[str, ...]:
    """Fill in omitted model or effort flags on a configured worker tier."""
    model = worker_models.cli_model(kind, args)
    model_flag, default_model, *effort = quota_select.model_args_for(kind, model)
    if model is None:
        args = (model_flag, default_model, *args)
    if any(
        arg.partition("=")[0] in ("--reasoning-effort", "--effort")
        or arg.removeprefix("-c=").startswith("model_reasoning_effort=")
        for arg in args
    ):
        return args
    return (*args, *effort)


def resolve_target(
    tier: Tier,
    tiers: Mapping[Tier, tuple[TierTarget, ...]] | None,
    *,
    fallback: quota_select.SelectContext | None = None,
    model: str | None = None,
) -> tuple[Kind, tuple[str, ...]]:
    """Use compatible tier flags, or resolve the host from the selection context."""
    explicit = parse_kind(fallback.explicit_kind or "") if fallback else None
    for target in (tiers or {}).get(tier, ()):
        kind = parse_kind(target.kind)
        if kind is not None and explicit in (None, kind):
            args = (
                worker_models.launch_args(kind, target.cli_args, model)
                if model
                else target.cli_args
            )
            return kind, tier_args(kind, args)
    if fallback is not None:
        kind, args = quota_select.select_host(fallback)
        return kind, quota_select.model_args_for(
            kind, model, role=fallback.role
        ) if model else args
    return "claude", ()
