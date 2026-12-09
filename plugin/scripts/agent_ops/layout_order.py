"""Pure tree-order computation for the Herdr workspace sidebar."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.oversee_target import LEGACY_WORKSPACE_LABEL, WORKSPACE_LABEL

if TYPE_CHECKING:
    from collections.abc import Mapping

_ACTIVITY_RANK = {"working": 0, "blocked": 1, "idle": 2, "done": 3, "unknown": 4}


@dataclass(frozen=True)
class WorkspaceRow:
    """Minimal Herdr workspace entry used for sidebar ordering."""

    workspace_id: str
    label: str
    status: str = "unknown"


def _dfs_division_labels(configured: Mapping[str, divisions.Division]) -> list[str]:
    roots = [
        div
        for div in configured.values()
        if not div.parent or div.parent not in configured
    ]
    seen: set[str] = set()
    ordered: list[str] = []

    def visit(div: divisions.Division) -> None:
        if div.name in seen:
            return
        seen.add(div.name)
        ordered.append(divisions.workspace_label(div))
        for child in divisions_match.child_divisions(div.name, configured):
            visit(child)

    for root in roots:
        visit(root)
    return ordered


def _is_worker(label: str) -> bool:
    return label == "ao" or label.startswith(("agent-ops:", "agent-runs:"))


def _worker_sort_key(item: tuple[int, WorkspaceRow]) -> tuple[int, int, int]:
    idx, row = item
    rank = _ACTIVITY_RANK.get(row.status, 4)
    is_legacy = 0 if row.label == "ao" else 1
    return (rank, is_legacy, idx)


def compute_order(
    workspaces: list[WorkspaceRow],
    configured: Mapping[str, divisions.Division],
) -> list[WorkspaceRow]:
    """Return workspaces ordered: oversee -> ovr:* tree -> ~ -> interactive -> workers."""
    top: list[WorkspaceRow] = []
    ovr_by_label: dict[str, list[WorkspaceRow]] = {}
    home: list[WorkspaceRow] = []
    interactive: list[WorkspaceRow] = []
    workers: list[tuple[int, WorkspaceRow]] = []

    for idx, row in enumerate(workspaces):
        if row.label in (WORKSPACE_LABEL, LEGACY_WORKSPACE_LABEL):
            top.append(row)
        elif row.label.startswith("ovr:"):
            ovr_by_label.setdefault(row.label, []).append(row)
        elif row.label == "~":
            home.append(row)
        elif _is_worker(row.label):
            workers.append((idx, row))
        else:
            interactive.append(row)

    ovr_ordered: list[WorkspaceRow] = []
    for label in _dfs_division_labels(configured):
        ovr_ordered.extend(ovr_by_label.pop(label, ()))
    for leftovers in ovr_by_label.values():
        ovr_ordered.extend(leftovers)

    workers_ordered = [row for _, row in sorted(workers, key=_worker_sort_key)]
    return [*top, *ovr_ordered, *home, *interactive, *workers_ordered]
