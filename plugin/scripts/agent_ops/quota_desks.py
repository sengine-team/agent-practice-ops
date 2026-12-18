"""Quota-aware model rotation for standing desks."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import host_pin
from agent_ops.commands import make_runner
from agent_ops.jsontypes import loads_object
from agent_ops.quota_detect import (
    QUOTA_SELECT_BIN,
    Kind,
    OverrideError,
    model_args_for,
    parse_kind,
    picked_model_args,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def pick_oversee(
    role: str,
    explicit_kind: str | None = None,
    *,
    slot: int = 0,
    fixed_model: bool = False,
) -> tuple[Kind, tuple[str, ...]]:
    """Resolve a standing desk pin or select a quota-eligible model.

    General Staff (``oversee``) prefers agy at gemini-4-neon-low on every
    start; other providers are used only when quota-select rejects agy.
    Division leaders rotate providers and tiers by ``slot``.
    """
    kind, model = host_pin.desk_pin()
    requested = parse_kind(explicit_kind)
    if requested is not None and requested in host_pin.DESK_POOL_KINDS:
        return requested, model_args_for(requested, role=role)
    if kind is not None or model or fixed_model:
        kind = kind or "agy"
        return kind, model_args_for(kind, model, role=role)
    return _pool_pick(slot, role) or ("agy", model_args_for("agy", role=role))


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
        tier, effort, preferred = "balanced", "low", "agy"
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
    excluded = [
        flag
        for kind in kinds
        if kind != preferred and kind not in exclude
        for flag in ("--exclude", kind)
    ]
    for excluded_kinds in (excluded, []):
        result = quota([*args, *excluded_kinds])
        data = loads_object(result.stdout) if result.returncode == 0 else None
        if (
            data is not None
            and (kind := parse_kind(data.get("kind"))) is not None
            and kind in kinds
            and kind not in exclude
        ):
            return kind, picked_model_args(kind, data, role, ("", ""))
    return None


_MODEL_KIND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("claude-", "claude"),
    ("opus", "claude"),
    ("sonnet", "claude"),
    ("haiku", "claude"),
    ("fable", "claude"),
    ("gpt-", "codex"),
    ("gemini-", "agy"),
    ("grok-", "grok"),
)
_MODEL_FLAGS = frozenset({"--model", "-m"})


def model_mismatch(kind: str, args: Sequence[str]) -> str:
    """Explain why ``args`` ask ``kind`` to run a model another host owns, or return ""."""
    model = ""
    for arg, nxt in zip(args, (*args[1:], ""), strict=False):
        flag, sep, value = arg.partition("=")
        if flag in _MODEL_FLAGS:
            model = value if sep else nxt
    low = model.lower()
    owner = next((k for p, k in _MODEL_KIND_PREFIXES if low.startswith(p)), kind)
    if owner == kind:
        return ""
    return f"model {model} is a {owner} model and cannot run on a {kind} host"


def require_model_fits(kind: str, args: Sequence[str]) -> None:
    """Refuse a launch whose model flag names a model another host kind owns."""
    if mismatch := model_mismatch(kind, args):
        raise OverrideError(mismatch)
