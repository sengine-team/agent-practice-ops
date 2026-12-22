"""Pure tree-order computation for the Herdr workspace sidebar."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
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


def _dfs_division_tags(configured: Mapping[str, divisions.Division]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []

    def visit(div: divisions.Division) -> None:
        if div.name in seen:
            return
        seen.add(div.name)
        ordered.append(div.tag)
        for child in divisions_match.child_divisions(div.name, configured):
            visit(child)

    for div in configured.values():
        if not div.parent or div.parent not in configured:
            visit(div)
    return ordered


def _worker_sort_key(
    by_activity: bool, item: tuple[int, WorkspaceRow]
) -> tuple[int, int, int]:
    idx, row = item
    if not by_activity:
        return (0, 0, idx)
    rank = _ACTIVITY_RANK.get(row.status, 4)
    is_legacy = 0 if (row.label == "ao" or row.label.endswith(":ao")) else 1
    return (rank, is_legacy, idx)


def _label_aliases(configured: Mapping[str, divisions.Division]) -> dict[str, str]:
    out: dict[str, str] = {}
    for div in configured.values():
        out[div.display_prefix] = div.tag
        out[divisions.worker_workspace_label(div)] = divisions.worker_workspace_label(
            div.tag
        )
    return out


def compute_order(
    workspaces: list[WorkspaceRow],
    configured: Mapping[str, divisions.Division],
    *,
    by_activity: bool = True,
) -> list[WorkspaceRow]:
    """Order urgent sign-in, General Staff, interactive workspaces, then each desk above its workers."""
    urgent: list[WorkspaceRow] = []
    top: list[WorkspaceRow] = []
    general_workers: list[WorkspaceRow] = []
    ovr_by_tag: dict[str, list[WorkspaceRow]] = {}
    scoped_ao: dict[str, list[tuple[int, WorkspaceRow]]] = {}
    interactive: list[WorkspaceRow] = []
    workers: list[tuple[int, WorkspaceRow]] = []
    aliases = _label_aliases(configured)

    for idx, row in enumerate(workspaces):
        if row.label == divisions.URGENT_LOGIN_WORKSPACE:
            urgent.append(row)
        elif row.label in (WORKSPACE_LABEL, LEGACY_WORKSPACE_LABEL):
            top.append(row)
        elif row.label == divisions.GENERAL_WORKER_LABEL:
            general_workers.append(row)
        elif tag := divisions_match.division_tag_from_label(row.label):
            ovr_by_tag.setdefault(aliases.get(tag, tag), []).append(row)
        elif row.label.endswith(":ao"):
            scoped_ao.setdefault(aliases.get(row.label, row.label), []).append(
                (idx, row)
            )
        elif divisions.is_worker_workspace(row.label):
            workers.append((idx, row))
        else:
            interactive.append(row)

    tree: list[WorkspaceRow] = []
    for tag in _dfs_division_tags(configured):
        tree.extend(ovr_by_tag.pop(tag, ()))
        tree.extend(row for _, row in scoped_ao.pop(f"{tag}:ao", ()))
    for tag, rows in ovr_by_tag.items():
        tree.extend(rows)
        tree.extend(row for _, row in scoped_ao.pop(f"{tag}:ao", ()))

    workers.extend(item for items in scoped_ao.values() for item in items)
    workers_ordered = [
        row for _, row in sorted(workers, key=partial(_worker_sort_key, by_activity))
    ]
    interactive.sort(key=lambda r: r.label != "chat")
    return [*urgent, *top, *general_workers, *interactive, *tree, *workers_ordered]
