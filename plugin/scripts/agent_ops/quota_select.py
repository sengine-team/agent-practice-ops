"""Opt-in host/model selection via ``agent-practice-quota-select`` with overseer fallback."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.commands import Runner, make_runner
from agent_ops.jsontypes import JsonObject, is_list, loads_object
from agent_ops.quota_detect import (
    DIVISION_AGY_MODEL as DIVISION_AGY_MODEL,
)
from agent_ops.quota_detect import (
    KINDS as KINDS,
)
from agent_ops.quota_detect import (
    OVERSEE_AGY_MODEL as OVERSEE_AGY_MODEL,
)
from agent_ops.quota_detect import (
    WORKER_AGY_MODEL as WORKER_AGY_MODEL,
)
from agent_ops.quota_detect import (
    Kind,
    default_model_args,
    detect_overseer_kind,
    model_args_for,
    parse_kind,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

QUOTA_SELECT_BIN = "agent-practice-quota-select"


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


def pick_via_quota(
    task: str,
    *,
    role: str = "build",
    quota_runner: Runner | None = None,
    exclude: tuple[str, ...] = (),
) -> tuple[Kind, tuple[str, ...]] | None:
    """Run opt-in ``agent-practice-quota-select pick --task <task>`` if installed.

    A pick in ``exclude`` gives way to the best-scored host outside it, with that host's
    default model flags, or None when every scored host is excluded or skipped.
    """
    runner = quota_runner
    if runner is None and shutil.which(QUOTA_SELECT_BIN) is not None:
        runner = make_runner(QUOTA_SELECT_BIN)
    if runner is None:
        return None
    res = runner(["pick", "--task", task])
    data = loads_object(res.stdout) if res.returncode == 0 else None
    kind = parse_kind(data.get("kind") or data.get("agent")) if data else None
    if data is None or kind is None:
        return None
    if kind in exclude:
        return _next_best(data, exclude, role)
    raw_model, raw_effort = data.get("model"), data.get("effort")
    model = raw_model if isinstance(raw_model, str) else ""
    effort = raw_effort if isinstance(raw_effort, str) else ""
    return kind, model_args_for(kind, model, effort, role=role)


def _score(row: JsonObject) -> float:
    value = row.get("value")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _next_best(
    data: JsonObject, exclude: tuple[str, ...], role: str
) -> tuple[Kind, tuple[str, ...]] | None:
    raw = data.get("scores")
    rows = [r for r in raw if isinstance(r, JsonObject)] if is_list(raw) else []
    for row in sorted(rows, key=_score, reverse=True):
        kind = parse_kind(row.get("kind") or row.get("agent"))
        if kind is not None and kind not in exclude and row.get("skipped") is None:
            return kind, default_model_args(kind, role)
    return None


def select_host(ctx: SelectContext) -> tuple[Kind, tuple[str, ...]]:
    """Choose host kind and model flags via explicit kind, quota-select, or overseer engine."""
    explicit = parse_kind(ctx.explicit_kind)
    if explicit is not None:
        return explicit, default_model_args(explicit, ctx.role)
    if ctx.use_quota:
        picked = pick_via_quota(ctx.task, role=ctx.role, quota_runner=ctx.quota_runner)
        if picked is not None:
            return picked
    detected = detect_overseer_kind(
        ctx.environ, ctx.herdr, division_agent=ctx.division_agent
    )
    fallback = detected if detected is not None else ctx.default_kind
    return fallback, default_model_args(fallback, ctx.role)


def pick_oversee(
    role: str,
    explicit_kind: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    herdr: Runner | None = None,
    division_agent: str = "",
) -> tuple[Kind, tuple[str, ...]]:
    """Select host and model flags for ``oversee``, division ``route``, or rotation."""
    return select_host(
        SelectContext(
            task="oversee",
            role=role,
            explicit_kind=explicit_kind or None,
            use_quota=True,
            environ=environ,
            herdr=herdr,
            division_agent=division_agent,
        )
    )


def pick_worker(
    mode: str,
    explicit_kind: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    herdr: Runner | None = None,
    quota_runner: Runner | None = None,
) -> tuple[Kind, tuple[str, ...]]:
    """Select host and model flags for ``agent-ops dispatch`` workers."""
    env = os.environ if environ is None else environ
    return select_host(
        SelectContext(
            task=mode,
            role=mode,
            explicit_kind=explicit_kind or None,
            use_quota=not explicit_kind,
            environ=env,
            herdr=herdr,
            quota_runner=quota_runner,
        )
    )


def resolve_spawn_host(
    kind: str | None,
    mode: str,
    environ: Mapping[str, str],
    herdr: Runner,
    *,
    quota_runner: Runner | None = None,
) -> tuple[Kind, tuple[str, ...]] | None:
    """Resolve ``agent-ops spawn`` host/model: validate explicit kind or pick via quota/overseer."""
    if kind:
        explicit = parse_kind(kind)
        return (
            None if explicit is None else (explicit, default_model_args(explicit, mode))
        )
    return select_host(
        SelectContext(
            task=mode,
            role=mode,
            default_kind="claude",
            environ=environ,
            herdr=herdr,
            quota_runner=quota_runner,
        )
    )
