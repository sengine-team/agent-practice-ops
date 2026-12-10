"""Traverse parent-child relationships between divisions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.divisions import Division


def child_divisions(
    name: str, divisions: Mapping[str, Division]
) -> tuple[Division, ...]:
    """Return direct child divisions whose ``parent`` is ``name``."""
    return tuple(div for div in divisions.values() if div.parent == name)


def descendant_names(name: str, divisions: Mapping[str, Division]) -> tuple[str, ...]:
    """Return ``name`` followed by all descendant division names (cycle-safe)."""
    seen: list[str] = [name]
    queue = [name]
    while queue:
        current = queue.pop(0)
        for child in child_divisions(current, divisions):
            if child.name not in seen:
                seen.append(child.name)
                queue.append(child.name)
    return tuple(seen)
