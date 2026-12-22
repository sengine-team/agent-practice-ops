"""Quota-floor detection and fallback helpers for ``agent_ops.quota_select``."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypeGuard

from agent_ops import host_pin
from agent_ops.quota_detect import (
    KINDS,
    QUOTA_SELECT_BIN,
    Kind,
    model_args_for,
    parse_kind,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


class _JsonObj(dict[str, object]):
    pass


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


class _Result(Protocol):
    @property
    def returncode(self) -> int: ...

    @property
    def stdout(self) -> str: ...


class FloorRunner(Protocol):
    """Subprocess runner returning ``returncode`` and ``stdout``."""

    def __call__(self, argv: Sequence[str], /) -> _Result: ...


class PickFn[R: FloorRunner](Protocol):
    """Callable matching ``quota_select.pick_via_quota``."""

    def __call__(
        self,
        task: str,
        *,
        role: str = "build",
        quota_runner: R | None = None,
        exclude: tuple[str, ...] = (),
        hints: tuple[str, str] = ("", ""),
    ) -> tuple[Kind, tuple[str, ...]] | None: ...


class FallbackRequest[R: FloorRunner](Protocol):
    """Fields ``avoid_fallback_floor`` reads from ``SelectContext``."""

    @property
    def task(self) -> str: ...

    @property
    def role(self) -> str: ...

    @property
    def explicit_kind(self) -> str | None: ...

    @property
    def use_quota(self) -> bool: ...

    @property
    def quota_runner(self) -> R | None: ...

    @property
    def strength(self) -> str: ...

    @property
    def effort(self) -> str: ...


@dataclass(frozen=True)
class FloorParams[R: FloorRunner]:
    """Inputs for ``avoid_floor``."""

    task: str
    role: str
    quota_runner: R | None = None
    hints: tuple[str, str] = ("", "")


def make_runner(program: str) -> FloorRunner:
    """Build a minimal subprocess runner for ``program``."""

    def _run(argv: Sequence[str], /) -> _Result:
        try:
            return subprocess.run(
                [program, *argv],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            # A slow quota refresh must not stop a desk or a worker from starting.
            return subprocess.CompletedProcess([program, *argv], 124, "", "timed out")

    return _run


def floored_kinds(task: str, runner: FloorRunner | None = None) -> frozenset[Kind]:
    """Return kinds agent-quota skips for ``task`` because they sit below their floor."""
    if runner is None:
        if shutil.which(QUOTA_SELECT_BIN) is None:
            return frozenset()
        runner = make_runner(QUOTA_SELECT_BIN)
    res = runner(["pick", "--task", task])
    if res.returncode != 0:
        return frozenset()
    try:
        data: object = json.loads(res.stdout, object_pairs_hook=_JsonObj)
    except ValueError:
        return frozenset()
    raw = data.get("scores") if isinstance(data, _JsonObj) else None
    rows = [r for r in raw if isinstance(r, _JsonObj)] if _is_list(raw) else []
    return frozenset(
        kind
        for row in rows
        if isinstance(skip := row.get("skipped"), str)
        and skip.startswith("below")
        and isinstance(raw_kind := row.get("kind") or row.get("agent"), str)
        and (kind := parse_kind(raw_kind)) is not None
    )


def avoid_floor[R: FloorRunner](
    kind: Kind,
    args: tuple[str, ...],
    params: FloorParams[R],
    *,
    pick_fn: PickFn[R],
) -> tuple[Kind, tuple[str, ...]]:
    """Keep a defaulted host unless agent-quota puts it below its floor; then pick another."""
    floored = floored_kinds(params.task, params.quota_runner)
    if kind not in floored:
        return kind, args
    picked = pick_fn(
        params.task,
        role=params.role,
        quota_runner=params.quota_runner,
        exclude=(*floored,),
        hints=params.hints,
    )
    if picked is not None:
        return picked
    open_kinds: list[Kind] = [k for k in KINDS if floored.isdisjoint((k,))]
    other: Kind = open_kinds[0] if open_kinds else kind
    return other, model_args_for(other, role=params.role, hints=params.hints)


def avoid_fallback_floor[R: FloorRunner](
    ctx: FallbackRequest[R],
    kind: Kind,
    args: tuple[str, ...],
    pick_fn: PickFn[R],
) -> tuple[Kind, tuple[str, ...]]:
    """Apply ``avoid_floor`` to non-explicit fallback selections."""
    if parse_kind(ctx.explicit_kind) is not None or ctx.use_quota:
        return kind, args
    params = FloorParams(
        ctx.task, ctx.role, ctx.quota_runner, (ctx.strength, ctx.effort)
    )
    return avoid_floor(kind, args, params, pick_fn=pick_fn)


def pick_chat_host[R: FloorRunner](
    explicit_kind: str | None,
    model_effort: tuple[str | None, str],
    quota_runner: R | None,
    pick_fn: PickFn[R],
) -> tuple[Kind, tuple[str, ...]]:
    """Resolve a chat host, skipping floored defaults unless ``explicit_kind`` is set."""
    model, effort = model_effort
    kind, pin_model = host_pin.chat_host(explicit_kind or "", model)
    args = model_args_for(kind, pin_model, effort, role="chat")
    if explicit_kind:
        return kind, args
    params = FloorParams("chat", "chat", quota_runner)
    return avoid_floor(kind, args, params, pick_fn=pick_fn)
