"""Choose quota-aware hosts and evaluate provider floors."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Literal, Protocol, cast

from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.commands import Runner

_QUOTA_BIN = "agent-practice-quota-select"
MIN_LEFT_PCT = 3.0
DESK_MIN_LEFT_PCT = 2.0
"""Standing desks may launch through 98 percent used; matches oversee-models.toml."""

Kind = Literal["claude", "codex", "grok", "agy"]
_KINDS: dict[str, Kind] = {
    "agy": "agy",
    "claude": "claude",
    "codex": "codex",
    "grok": "grok",
}


class HostRequest(Protocol):
    """Fields select_host reads from a quota selection request."""

    task: str
    role: str
    explicit_kind: str | None
    use_quota: bool
    default_kind: Kind
    environ: Mapping[str, str] | None
    herdr: Runner | None
    quota_runner: Runner | None
    division_agent: str
    strength: str
    effort: str


def score_under_floor(row: JsonObject, floor: float = MIN_LEFT_PCT) -> bool:
    """True when a quota score is under ``floor`` percent left."""
    skipped, left = row.get("skipped"), row.get("left_pct")
    # Quota status words its skips for the default floor, not for a desk's.
    if (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and (left < floor or floor != MIN_LEFT_PCT)
    ):
        return left < floor
    return isinstance(skipped, str) and skipped.startswith("below ")


def reply_under_floor(reply: str, kind: str, floor: float = MIN_LEFT_PCT) -> bool:
    """True when ``reply`` scores ``kind`` under the provider floor."""
    raw = (loads_object(reply) or JsonObject()).get("scores")
    return is_list(raw) and any(
        isinstance(row, JsonObject)
        and str(row.get("agent") or row.get("kind") or "") == kind
        and score_under_floor(row, floor)
        for row in raw
    )


def kind_under_floor(kind: str, runner: Runner, floor: float = MIN_LEFT_PCT) -> bool:
    """True when cached scores put ``kind`` under the provider floor."""
    try:
        res = runner(["status", "--no-refresh", "--json"])
    except (OSError, TypeError, ValueError, IndexError, KeyError, AttributeError):
        return False
    return res.returncode == 0 and reply_under_floor(res.stdout, kind, floor)


def _start_quota(program: str) -> Runner:
    from agent_ops.commands import make_runner

    return make_runner(program)


def cached_under_floor(
    kind: str,
    runner: Runner | None,
    *,
    use_quota: bool,
    floor: float = MIN_LEFT_PCT,
) -> bool:
    """True when cached scores put ``kind`` under the provider floor."""
    if runner is None and use_quota and shutil.which(_QUOTA_BIN) is not None:
        runner = _start_quota(_QUOTA_BIN)
    return runner is not None and kind_under_floor(kind, runner, floor)


def desk_under_floor(
    kind: str,
    runner_factory: Callable[..., Runner],
    floor: float = DESK_MIN_LEFT_PCT,
) -> bool:
    """True when the quota selector's cached score puts a desk kind under the floor."""
    if shutil.which(_QUOTA_BIN) is None:
        return False
    return kind_under_floor(kind, runner_factory(_QUOTA_BIN), floor)


def fallback_above_floor(
    role: str,
    skip: tuple[str, ...],
    runner_factory: Callable[..., Runner],
    model_args: Callable[..., tuple[str, ...]],
    pool: tuple[str, ...],
) -> tuple[Kind, tuple[str, ...]]:
    """First kind outside ``skip`` that is still above the floor for ``role``."""
    floor = DESK_MIN_LEFT_PCT if role in {"oversee", "route"} else MIN_LEFT_PCT
    above = [
        item
        for item in pool
        if item not in skip and not desk_under_floor(item, runner_factory, floor)
    ]
    rest = [item for item in pool if item not in skip]
    raw = above[0] if above else (rest[0] if rest else "agy")
    chosen = _KINDS.get(raw, "agy")
    return chosen, model_args(chosen, role=role)


def select_host(
    ctx: object,
    pick: Callable[..., tuple[Kind, tuple[str, ...]] | None],
    detect: Callable[..., Kind | None],
    flags: Callable[..., tuple[str, ...]],
    parse: Callable[[str | None], Kind | None],
) -> tuple[Kind, tuple[str, ...]]:
    """Choose a host, skipping an explicit kind that is under the quota floor."""
    request = cast("HostRequest", ctx)
    explicit = parse(request.explicit_kind)
    hints = (request.strength, request.effort)
    blocked = (
        explicit
        if explicit is not None
        and cached_under_floor(
            explicit, request.quota_runner, use_quota=request.use_quota
        )
        else None
    )
    if explicit is not None and blocked is None:
        return explicit, flags(
            explicit, effort=request.effort, role=request.role, hints=hints
        )
    picked = (
        pick(
            request.task,
            role=request.role,
            quota_runner=request.quota_runner,
            exclude=(blocked,) if blocked is not None else (),
            hints=hints,
        )
        if request.use_quota
        else None
    )
    if picked is not None and picked[0] != blocked:
        return picked
    fallback = (
        fallback_above_floor(
            request.role,
            (blocked,),
            _start_quota,
            flags,
            ("agy", "claude", "codex"),
        )[0]
        if blocked is not None
        else detect(
            request.environ, request.herdr, division_agent=request.division_agent
        )
        or request.default_kind
    )
    return fallback, flags(
        fallback, effort=request.effort, role=request.role, hints=hints
    )
