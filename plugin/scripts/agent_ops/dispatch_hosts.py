"""Choose the provider and model for a run unit or route session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import quota_desks, quota_host_policy, quota_select, worker_models
from agent_ops.commands import owned_optional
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
    owned = owned_optional(chosen, model)
    allow_fallback = model is None and (kind is not None or run.worker_kind != "codex")
    return _with_run_config(
        run,
        (
            chosen,
            quota_select.model_args_for(chosen, owned, role=role)
            if owned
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
    pinned = quota_select.active_override("route")
    if pinned is not None and not quota_host_policy.cached_under_floor(
        pinned[0], None, use_quota=True
    ):
        return _with_run_config(run, (*pinned, False))
    kind, extra = quota_select.oversee_host("route", run.worker_kind)
    if quota_host_policy.cached_under_floor(kind, None, use_quota=True):
        kind, extra = quota_desks.pick_oversee("route", exclude=(kind,))
    model = owned_optional(kind, run.worker_model)
    if model:
        return _with_run_config(
            run,
            (
                kind,
                worker_models.launch_args(kind, extra, model, environ),
                False,
            ),
        )
    return _with_run_config(run, (kind, extra, not run.worker_model))


def _codex_run_host(run: Run) -> tuple[Kind, tuple[str, ...], bool]:
    model = owned_optional(
        "codex", run.worker_model if run.worker_kind == "codex" else None
    )
    args = quota_select.model_args_for("codex", model)
    return (
        "codex",
        quota_desks.codex_config_args("codex", args, run.codex_config),
        False,
    )


def _with_run_config(
    run: Run, host: tuple[Kind, tuple[str, ...], bool]
) -> tuple[Kind, tuple[str, ...], bool]:
    """Add the run's Codex overrides to a codex launch; other hosts launch unchanged."""
    if host[0] != "codex":
        return host
    return quota_desks.with_codex_config(host, run.codex_config)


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
        if (
            kind is not None
            and explicit in (None, kind)
            and not (
                fallback is not None and quota_select.host_under_floor(fallback, kind)
            )
        ):
            owned = owned_optional(kind, model)
            args = (
                worker_models.launch_args(kind, target.cli_args, owned)
                if owned
                else target.cli_args
            )
            return kind, tier_args(kind, args)
    if fallback is not None:
        kind, args = quota_select.select_host(fallback)
        owned = owned_optional(kind, model)
        return (
            kind,
            quota_select.model_args_for(kind, owned, role=fallback.role)
            if owned
            else args,
        )
    return "claude", ()
