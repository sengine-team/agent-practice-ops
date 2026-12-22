"""Validate the scope of a delegable Sprawl grant."""

from __future__ import annotations

import datetime
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from agent_ops import sprawl_exact

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from agent_ops.sprawl_repo import Charters

ID = re.compile(r"[A-Za-z0-9_.-]+")
_PKG = re.compile(r"(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_.-]+")
BUDGET = re.compile(r"module\.([A-Za-z0-9_.-]+)\.budget_lines->([1-9][0-9]{0,5})")
DIGEST = re.compile(r"[0-9a-f]{12,64}")
ACCEPTED_CAP = re.compile(r"guardrails\.max_accepted->([1-9][0-9]{0,5})")
CAPABILITIES = frozenset(
    {
        "subprocess",
        "network",
        "database",
        "ui",
        "llm",
        "crypto",
        "system-bus",
        "browser",
    }
)
MAX_ACCEPTED_EXPIRY_DAYS = 90
EXTERNAL_DEP_CHECKS = (
    "external-dep beats-custom=true license=compatible health=ok spend=0"
)
_ISO_LEN = 10
_PAIR_LEN = 2
_RESERVED_MODULES = frozenset({"tests", "unassigned"})
_OWNER_TIER = "grant new modules with new-module:<name>; unvetted third-party dependencies stay with the owner"


def _plan_path(target: str) -> bool:
    path = PurePosixPath(target)
    text_ok = (bool(target), target.isprintable(), not ({"=", "\\"} & set(target)))
    path_ok = (not path.is_absolute(), ".." not in path.parts, path.suffix == ".md")
    return all((*text_ok, *path_ok, path.as_posix() == target))


def _pair(target: str, *, allow_pkg: bool = False) -> tuple[str, str] | None:
    parts = target.split("->")
    right = _PKG if allow_pkg else ID
    if (
        len(parts) != _PAIR_LEN
        or ID.fullmatch(parts[0]) is None
        or right.fullmatch(parts[1]) is None
    ):
        return None
    return parts[0], parts[1]


def _missing(names: tuple[str, ...], modules: Collection[str]) -> str:
    absent = ", ".join(name for name in names if name not in modules)
    return (
        f"{absent} is not a [[module]] in agent-practice-sprawl.toml; {_OWNER_TIER}"
        if absent
        else ""
    )


def _edge_or_split_problem(kind: str, target: str, modules: Collection[str]) -> str:
    pair = _pair(target, allow_pkg=kind == "external-dep")
    if pair is None or pair[0] == pair[1]:
        shapes = {
            "edge": "<from>-><to>",
            "new-module": "<parent>-><child>",
            "external-dep": "<module>-><package>",
        }
        return f"{kind}:{target} is not {shapes[kind]}; {_OWNER_TIER}"
    if all((kind in {"new-module", "external-dep"}, pair[1] in _RESERVED_MODULES)):
        return f"{kind}:{target} cannot target reserved module {pair[1]!r}"
    if all((kind == "external-dep", pair[1] in modules)):
        return f"{kind}:{target} names an existing module; use edge instead"
    required = pair if kind == "edge" else (pair[0],)
    return _missing(required, modules)


def _simple_problem(kind: str, target: str, _modules: Collection[str]) -> str:
    valid = _plan_path(target) if kind == "plan-budget" else ID.fullmatch(target)
    return "" if valid else f"{kind} target {target!r} is malformed"


def _accepted_cap_problem(_kind: str, target: str, _modules: Collection[str]) -> str:
    if ACCEPTED_CAP.fullmatch(target) is not None:
        return ""
    return (
        f"accepted-cap:{target} is not guardrails.max_accepted-><N>; "
        "other guardrails and digests stay with the owner"
    )


def _budget_problem(_kind: str, target: str, modules: Collection[str]) -> str:
    if DIGEST.fullmatch(target) is not None:
        return ""
    match = BUDGET.fullmatch(target)
    if match is None:
        return (
            f"limit-weakening:{target} is not module.<name>.budget_lines-><N> or a digest; "
            "unreviewed digests and other limits stay with the owner"
        )
    return _missing((match[1],), modules)


def budget_keys(
    target: str, _roots: tuple[Path, Path], charts: tuple[Charters, Charters]
) -> list[str]:
    """Export the budget key while the checkout stays within its granted cap."""
    match = BUDGET.fullmatch(target)
    if match is None:
        return []
    name, cap = match[1], int(match[2])
    before = opt_int(charts[0].get(name, {}).get("budget_lines"))
    after = opt_int(charts[1].get(name, {}).get("budget_lines"))
    within = (
        before is not None and after is not None and all((before < cap, after <= cap))
    )
    return [f"module.{name}.budget_lines"] if within else []


def _capability_problem(_kind: str, target: str, modules: Collection[str]) -> str:
    pair = _pair(target)
    if pair is None or pair[1] not in CAPABILITIES:
        return (
            f"capability:{target} is not <module>-><capability>; "
            "unknown capabilities and third-party dependencies stay with the owner"
        )
    return _missing((pair[0],), modules)


def _new_module_problem(_kind: str, target: str, modules: Collection[str]) -> str:
    if "->" in target:
        return _edge_or_split_problem("new-module", target, modules)
    if ID.fullmatch(target) is None:
        return f"new-module:{target} is not <module> or <parent>-><child>"
    if target in _RESERVED_MODULES:
        return f"new-module:{target} cannot target reserved module {target!r}"
    return ""


_CHECKERS = {
    "exact": sprawl_exact.target_problem,
    "plan-budget": _simple_problem,
    "redesign": _simple_problem,
    "accepted-cap": _accepted_cap_problem,
    "limit-weakening": _budget_problem,
    "edge": _edge_or_split_problem,
    "new-module": _new_module_problem,
    "external-dep": _edge_or_split_problem,
    "capability": _capability_problem,
}


def target_problem(kind: str, target: str, modules: Collection[str]) -> str:
    """Why ``kind:target`` is not a delegable Sprawl scope, or "" when it is."""
    checker = _CHECKERS.get(kind)
    if checker is None:
        return f"{kind}:{target} is not a delegable Sprawl scope; {_OWNER_TIER}"
    return checker(kind, target, modules)


def opt_int(value: object) -> int | None:
    """Return an integer that is not a bool, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_iso(value: object) -> datetime.date | None:
    if not isinstance(value, str) or len(value) != _ISO_LEN:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def valid_edge_expiry(entry: Mapping[str, object], today: datetime.date) -> bool:
    """Whether an accepted baseline edge carries a valid expiry within 90 days."""
    expiry = _parse_iso(entry.get("expires"))
    if expiry is None or not 0 <= (expiry - today).days <= MAX_ACCEPTED_EXPIRY_DAYS:
        return False
    accepted_raw = entry.get("accepted")
    if not isinstance(accepted_raw, str):
        return True
    accepted = _parse_iso(accepted_raw)
    return (
        accepted is not None
        and 0 <= (expiry - accepted).days <= MAX_ACCEPTED_EXPIRY_DAYS
    )
