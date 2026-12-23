"""Quota-aware model rotation for standing desks."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import host_pin
from agent_ops.commands import make_runner
from agent_ops.commands import model_mismatch as model_mismatch
from agent_ops.jsontypes import loads_object
from agent_ops.quota_detect import (
    QUOTA_SELECT_BIN,
    Kind,
    OverrideError,
    model_args_for,
    parse_kind,
    picked_model_args,
)
from agent_ops.quota_floor import floored_kinds
from agent_ops.quota_host_policy import (
    DESK_MIN_LEFT_PCT,
    desk_under_floor,
    fallback_above_floor,
    reply_under_floor,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def _desk_available(candidate: str, *, use_pin: bool, floored: frozenset[Kind]) -> bool:
    return (not use_pin or candidate not in floored) and not desk_under_floor(
        candidate, make_runner
    )


def pick_oversee(
    role: str,
    explicit_kind: str | None = None,
    *,
    slot: int = 0,
    fixed_model: bool = False,
    exclude: tuple[str, ...] = (),
) -> tuple[Kind, tuple[str, ...]]:
    """Resolve a standing desk pin or select a quota-eligible model.

    General Staff (``oversee``) autoselects from the balanced low-effort pool
    (agy, claude, codex) on every start. Division leaders rotate providers
    and tiers by ``slot``. Kinds in ``exclude`` or under the quota floor are
    skipped.
    """
    kind, model = host_pin.desk_pin()
    requested = parse_kind(explicit_kind)
    floored = floored_kinds("oversee")
    skip = [item for item in exclude if item]
    pinned = kind or ("agy" if model or fixed_model else None)
    for candidate, use_pin in ((requested, False), (pinned, True)):
        if candidate not in host_pin.DESK_POOL_KINDS or candidate in skip:
            continue
        if _desk_available(candidate, use_pin=use_pin, floored=floored):
            return candidate, model_args_for(
                candidate, model if use_pin else None, role=role
            )
        skip.append(candidate)
    excluded = tuple(dict.fromkeys((*skip, *floored)))
    found = _pool_pick(slot, role, exclude=excluded)
    return found or fallback_above_floor(
        role,
        excluded,
        make_runner,
        model_args_for,
        host_pin.DESK_POOL_KINDS,
    )


def pick_desk_fallback(role: str) -> tuple[Kind, tuple[str, ...]] | None:
    """Find a standing desk model when Codex cannot start."""
    return _pool_pick(0, role, exclude=("codex",))


def _pool_pick(
    slot: int, role: str, *, exclude: tuple[str, ...] = ()
) -> tuple[Kind, tuple[str, ...]] | None:
    if shutil.which(QUOTA_SELECT_BIN) is None:
        return None
    kinds = host_pin.DESK_POOL_KINDS
    if role == "oversee":
        tier, effort, preferred = "balanced", "low", None
    else:
        tier, effort = (("fast", "medium"), ("balanced", "low"))[
            (slot // len(kinds)) % 2
        ]
        preferred = kinds[slot % len(kinds)]
    profiles = Path(__file__).with_name("oversee-models.toml")
    args = [
        "pick",
        "--task",
        "oversee",
        "--profiles",
        str(profiles),
        "--strength",
        tier,
        "--effort",
        effort,
        "--exclude",
        "grok",
    ]
    args += [flag for kind in exclude for flag in ("--exclude", kind)]
    quota = make_runner(QUOTA_SELECT_BIN)
    attempts: tuple[list[str], ...] = (
        ([],)
        if preferred is None
        else (
            [
                flag
                for kind in kinds
                if kind != preferred and kind not in exclude
                for flag in ("--exclude", kind)
            ],
            [],
        )
    )
    for excluded_kinds in attempts:
        result = quota([*args, *excluded_kinds])
        data = loads_object(result.stdout) if result.returncode == 0 else None
        kind = parse_kind(data.get("kind")) if data is not None else None
        if data is not None and _pool_kind_kept(kind, kinds, exclude, result.stdout):
            return kind, picked_model_args(kind, data, role, ("", ""))
    return None


def _pool_kind_kept(
    kind: str | None,
    kinds: tuple[str, ...],
    exclude: tuple[str, ...],
    reply: str,
) -> TypeGuard[Kind]:
    """True when a selector kind is in the desk pool and still above the floor."""
    return (
        kind in kinds
        and kind not in exclude
        and not reply_under_floor(reply, kind, DESK_MIN_LEFT_PCT)
        if kind is not None
        else False
    )


def require_model_fits(kind: str, args: Sequence[str]) -> None:
    """Refuse a launch whose model flag names a model another host kind owns."""
    if mismatch := model_mismatch(kind, args):
        raise OverrideError(mismatch)


def codex_config_args(
    kind: str, args: tuple[str, ...], config: Sequence[str]
) -> tuple[str, ...]:
    """Append each ``KEY=VALUE`` as a per-launch Codex ``-c`` override.

    The override applies to this launch only; ~/.codex/config.toml is never written.
    """
    if not config:
        return args
    if kind != "codex":
        raise ValueError(f"--codex-config applies only to codex workers, not {kind}")
    for item in config:
        key, sep, _ = item.partition("=")
        if not sep or not key.strip() or key != key.strip():
            raise ValueError(f"--codex-config expects KEY=VALUE, got {item!r}")
    return (*args, *(arg for item in config for arg in ("-c", item)))


def with_codex_config[K: str](
    host: tuple[K, tuple[str, ...], bool], config: Sequence[str]
) -> tuple[K, tuple[str, ...], bool]:
    """Add Codex overrides to a launch; they turn provider fallback off."""
    if not config:
        return host
    kind, args, _fallback = host
    return kind, codex_config_args(kind, args, config), False


def check_codex_config(kind: str | None, config: Sequence[str]) -> None:
    """Refuse malformed overrides, or overrides on an explicit non-codex host."""
    _ = codex_config_args(kind or "codex", (), config)
