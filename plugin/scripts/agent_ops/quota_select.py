"""Opt-in host/model selection via ``agent-practice-quota-select`` with overseer fallback."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import Runner, make_runner
from agent_ops.host_pin import worker_effort as worker_effort
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.quota_desks import pick_desk_fallback as pick_desk_fallback
from agent_ops.quota_desks import pick_oversee as pick_oversee
from agent_ops.quota_detect import (
    DIVISION_AGY_MODEL,
    KINDS,
    OVERSEE_AGY_MODEL,
    QUOTA_SELECT_BIN,
    WORKER_AGY_MODEL,
    Kind,
    detect_overseer_kind,
    model_args_for,
    parse_kind,
    picked_model_args,
    stale_hint_flags,
)
from agent_ops.quota_detect import OverrideError as OverrideError
from agent_ops.quota_detect import oversee_host as oversee_host
from agent_ops.quota_floor import avoid_fallback_floor
from agent_ops.quota_floor import pick_chat_host as _pick_chat_host
from agent_ops.quota_host_policy import cached_under_floor, score_under_floor
from agent_ops.quota_host_policy import reply_under_floor as reply_under_floor
from agent_ops.quota_host_policy import select_host as choose_host

_ = (DIVISION_AGY_MODEL, KINDS, OVERSEE_AGY_MODEL, WORKER_AGY_MODEL)

if TYPE_CHECKING:
    from collections.abc import Mapping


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
    # Only the task-aware picker can apply scoped overrides.
    if data.get("active") is False or data.get("task") is not None:
        return None
    kind = parse_kind(data.get("agent"))
    model = data.get("model")
    if (
        data.get("active") is not True
        or kind is None
        or not isinstance(model, str | None)
    ):
        raise OverrideError("Invalid active override from agent-quota")
    return kind, picked_model_args(kind, data, role, hints, override=True)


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
    if _kind_blocked(kind, exclude, res.stdout):
        return _next_best(data, (*exclude, kind), role, hints)
    if hints[0] == "frontier" and kind != "codex":
        astra = _next_best(data, (*exclude, "claude", "grok", "agy"), role, hints)
        if astra is not None:
            return astra
    return kind, picked_model_args(kind, data, role, hints)


def _kind_blocked(kind: str, exclude: tuple[str, ...], reply: str) -> bool:
    return kind in exclude or reply_under_floor(reply, kind)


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
        if (
            kind is not None
            and kind not in exclude
            and row.get("skipped") is None
            and not score_under_floor(row)
        ):
            return kind, model_args_for(kind, role=role, hints=hints)
    return None


def host_under_floor(ctx: SelectContext, kind: str) -> bool:
    """True when cached scores put ``kind`` under the provider floor."""
    return cached_under_floor(kind, ctx.quota_runner, use_quota=ctx.use_quota)


def pick_chat_host(
    explicit_kind: str | None,
    model: str | None,
    effort: str,
    quota_runner: Runner | None = None,
) -> tuple[Kind, tuple[str, ...]]:
    """Resolve a chat host, skipping floored defaults unless ``explicit_kind`` is set."""
    return _pick_chat_host(explicit_kind, (model, effort), quota_runner, pick_via_quota)


def select_host(ctx: SelectContext) -> tuple[Kind, tuple[str, ...]]:
    """Choose host kind and model flags via explicit kind, quota-select, or overseer engine."""
    kind, args = choose_host(
        ctx, pick_via_quota, detect_overseer_kind, model_args_for, parse_kind
    )
    return avoid_fallback_floor(ctx, kind, args, pick_via_quota)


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
