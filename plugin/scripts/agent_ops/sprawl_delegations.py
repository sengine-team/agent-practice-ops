"""Read the owner-configured Sprawl remit for a division and repository."""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import divisions
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from pathlib import Path

KINDS = frozenset({"plan-budget", "redesign", "limit-weakening", "edge"})


def is_table(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded TOML value is a table."""
    return isinstance(value, dict)


def _target(item: dict[str, object]) -> str | None:
    if "target" not in item:
        return ""
    value = item["target"]
    return (
        value if isinstance(value, str) and value.strip() and "repo" in item else None
    )


def delegation_refs(repo: Path, division: str) -> set[tuple[str, str, str]]:
    try:
        with divisions.config_path().open("rb") as source:
            entries: object = tomllib.load(source).get("sprawl_delegations")
    except (OSError, ValueError):
        return set()
    if not is_list(entries):
        return set()

    refs: set[tuple[str, str, str]] = set()
    for item in entries:
        if not is_table(item) or item.get("division") != division:
            continue
        if item.get("repo", str(repo)) != str(repo):
            continue
        kinds: object = item.get("kinds")
        evidence: object = item.get("evidence")
        target = _target(item)
        if (
            is_list(kinds)
            and isinstance(evidence, str)
            and evidence.strip()
            and target is not None
        ):
            refs.update(
                (kind, evidence, target)
                for kind in kinds
                if isinstance(kind, str) and kind in KINDS
            )
    return refs
