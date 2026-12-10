"""Read the owner-configured Sprawl remit for a division and repository."""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import divisions
from agent_ops.jsontypes import is_list

if TYPE_CHECKING:
    from pathlib import Path

_KINDS = frozenset({"plan-budget", "redesign"})


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def delegation_refs(repo: Path, division: str) -> set[tuple[str, str]]:
    try:
        with divisions.config_path().open("rb") as source:
            entries: object = tomllib.load(source).get("sprawl_delegations")
    except (OSError, ValueError):
        return set()
    if not is_list(entries):
        return set()

    refs: set[tuple[str, str]] = set()
    for item in entries:
        if not _is_table(item):
            continue
        kinds: object = item.get("kinds")
        evidence: object = item.get("evidence")
        if (
            item.get("repo") == str(repo)
            and item.get("division") == division
            and is_list(kinds)
            and isinstance(evidence, str)
            and evidence.strip()
        ):
            refs.update(
                (kind, evidence)
                for kind in kinds
                if isinstance(kind, str) and kind in _KINDS
            )
    return refs
