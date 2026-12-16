"""Opt-in host/model selection via ``agent-practice-quota-select`` with overseer fallback."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.quota_detect import (
    AGY_WORKER_ROLES,
    DIVISION_AGY_MODEL,
    KINDS,
    OVERSEE_AGY_MODEL,
    WORKER_AGY_MODEL,
    Kind,
    detect_overseer_kind,
    model_args_for,
    oversee_host,
    parse_kind,
    stale_hint_flags,
)

_ = (DIVISION_AGY_MODEL, KINDS, OVERSEE_AGY_MODEL, WORKER_AGY_MODEL)

if TYPE_CHECKING:
    from collections.abc import Mapping

QUOTA_SELECT_BIN = "agent-practice-quota-select"


class OverrideError(ValueError):
    """The quota service could not determine a usable temporary override."""


def active_override(
    role: str, *, hints: tuple[str, str] = ("", "")
) -> tuple[Kind, tuple[str, ...]] | None:
    """Read the effective override from agent-quota, which owns expiry and exhaustion."""
    if shutil.which("agent-quota") is None:
        return None
    result = make_runner("agent-quota", seconds=10)(
        ["override", "show", "--json", "--no-refresh"]
    )
    if result.returncode == 2 and "invalid choice: 'override'" in result.stderr:
        return None
    data = loads_object(result.stdout) if result.returncode == 0 else None
    if data is None:
        code = result.returncode
        bare = f"exit {code}" if code else "invalid JSON response"
        detail = (result.stderr or result.stdout).strip() or bare
        raise OverrideError(f"Cannot check temporary quota override: {detail}")
    if data.get("active") is False:
        return None
    kind = parse_kind(data.get("agent"))
    model, effort = data.get("model"), data.get("effort")
    if (
        data.get("active") is not True
        or kind is None
        or (model is not None and not isinstance(model, str))
    ):
        raise OverrideError("Invalid active override from agent-quota")
    return kind, model_args_for(
        kind, model, effort if isinstance(effort, str) else "", role=role, hints=hints
    )


@dataclass(frozen=True)
class SelectContext:
    """Inputs for opt-in quota selection and overseer-engine fallback."""

    task: str
    role: str = "build"
    explicit_kind: str | None = None
    use_quota: bool = True
    default_kind: Kind = "agy"
    environ: Mapping[str, str] | None = None
    herdr: Runner | None = None
    quota_runner: Runner | None = None
    division_agent: str = ""
    strength: str = ""
    effort: str = ""

    def override(self) -> tuple[Kind, tuple[str, ...]] | None:
        """Resolve a temporary override with this request's tier hints."""
        return active_override(self.role, hints=(self.strength, self.effort))


def pick_via_quota(
    task: str,
    *,
    role: str = "build",
    quota_runner: Runner | None = None,
    exclude: tuple[str, ...] = (),
    hints: tuple[str, str] = ("", ""),
) -> tuple[Kind, tuple[str, ...]] | None:
    bin_ok = shutil.which(QUOTA_SELECT_BIN)
    runner = quota_runner or (make_runner(QUOTA_SELECT_BIN) if bin_ok else None)
    if runner is None:
        return None
    argv = ["pick", "--task", task]
    argv += ("--strength", hints[0]) if hints[0] else ()
    argv += ("--effort", hints[1]) if hints[1] else ()
    res = runner(argv)
    if stale_hint_flags(res, *hints):
        res = runner(argv[:3])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    if (
        data is None
        or (kind := parse_kind(data.get("kind") or data.get("agent"))) is None
    ):
        return None
    if kind in exclude:
        return _next_best(data, exclude, role, hints)
    return kind, _picked_args(kind, data, role, hints)


def _picked_args(
    kind: Kind, data: JsonObject, role: str, hints: tuple[str, str]
) -> tuple[str, ...]:
    if kind == "agy" and role in AGY_WORKER_ROLES:
        # Quota ranks providers, but only the caller's hints set an agy worker tier.
        return model_args_for(kind, role=role, hints=hints)
    raw_model, raw_effort = data.get("model"), data.get("effort")
    model = raw_model if isinstance(raw_model, str) else ""
    picked = raw_effort if isinstance(raw_effort, str) else ""
    return model_args_for(kind, model, picked, role=role)


def _score(row: JsonObject) -> float:
    value = row.get("value")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _next_best(
    data: JsonObject, exclude: tuple[str, ...], role: str, hints: tuple[str, str]
) -> tuple[Kind, tuple[str, ...]] | None:
    raw = data.get("scores")
    rows = [r for r in raw if isinstance(r, JsonObject)] if is_list(raw) else []
    for row in sorted(rows, key=_score, reverse=True):
        kind = parse_kind(row.get("kind") or row.get("agent"))
        if kind is not None and kind not in exclude and row.get("skipped") is None:
            return kind, model_args_for(kind, role=role, hints=hints)
    return None


def select_host(ctx: SelectContext) -> tuple[Kind, tuple[str, ...]]:
    """Choose host kind and model flags via explicit kind, quota-select, or overseer engine."""
    explicit = parse_kind(ctx.explicit_kind)
    hints = (ctx.strength, ctx.effort)
    if explicit is not None:
        return explicit, model_args_for(
            explicit, effort=ctx.effort, role=ctx.role, hints=hints
        )
    if ctx.use_quota:
        picked = pick_via_quota(
            ctx.task, role=ctx.role, quota_runner=ctx.quota_runner, hints=hints
        )
        if picked is not None:
            return picked
    fallback = (
        detect_overseer_kind(ctx.environ, ctx.herdr, division_agent=ctx.division_agent)
        or ctx.default_kind
    )
    return fallback, model_args_for(fallback, role=ctx.role, hints=hints)


def pick_oversee(
    role: str,
    explicit_kind: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    herdr: Runner | None = None,
    division_agent: str = "",
) -> tuple[Kind, tuple[str, ...]]:
    """Pin ``oversee`` and division ``route`` desks to ``agy`` unless a kind is named."""
    _ = (environ, herdr, division_agent)
    return oversee_host(role, explicit_kind)


def resolve_spawn_host(
    kind: str | None,
    mode: str,
    environ: Mapping[str, str],
    herdr: Runner,
    *,
    quota_runner: Runner | None = None,
) -> tuple[Kind, tuple[str, ...]] | None:
    """Resolve ``agent-ops spawn`` host/model: validate explicit kind or pick via quota/overseer."""
    if kind and parse_kind(kind) is None:
        return None
    return select_host(
        SelectContext(
            mode,
            mode,
            kind,
            default_kind="claude",
            environ=environ,
            herdr=herdr,
            quota_runner=quota_runner,
        )
    )
