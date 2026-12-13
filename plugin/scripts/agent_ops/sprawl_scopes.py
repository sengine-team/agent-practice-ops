"""Validate the scope of a delegable Sprawl grant."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

ID = re.compile(r"[A-Za-z0-9_.-]+")
BUDGET = re.compile(r"module\.([A-Za-z0-9_.-]+)\.budget_lines->([1-9][0-9]{0,5})")
_EDGE_ENDS = 2
_OWNER_TIER = "new modules and third-party dependencies stay with the owner"


def _plan_path(target: str) -> bool:
    if not target or not target.isprintable() or "=" in target or "\\" in target:
        return False
    path = PurePosixPath(target)
    return (
        not path.is_absolute()
        and ".." not in path.parts
        and path.suffix == ".md"
        and path.as_posix() == target
    )


def _module_names(kind: str, target: str) -> tuple[str, ...] | None:
    if kind == "limit-weakening":
        match = BUDGET.fullmatch(target)
        return None if match is None else (match[1],)
    names = tuple(target.split("->"))
    distinct = len(names) == len(set(names)) == _EDGE_ENDS
    return names if distinct and all(ID.fullmatch(n) for n in names) else None


def target_problem(kind: str, target: str, modules: Collection[str]) -> str:
    """Why ``kind:target`` is not a delegable Sprawl scope, or "" when it is."""
    if kind in {"plan-budget", "redesign"}:
        valid = _plan_path(target) if kind == "plan-budget" else ID.fullmatch(target)
        return "" if valid else f"{kind} target {target!r} is malformed"
    names = _module_names(kind, target) if kind in {"limit-weakening", "edge"} else None
    if names is None:
        return (
            f"{kind}:{target} is not module.<name>.budget_lines-><N> or <from>-><to>; "
            "digests and other limits stay with the owner"
        )
    missing = ", ".join(n for n in names if n not in modules)
    return (
        f"{missing} is not a [[module]] in agent-practice-sprawl.toml; {_OWNER_TIER}"
        if missing
        else ""
    )
