"""Workspace-tab classification and suffix extraction for ``relabel``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.jsontypes import JsonObject


@dataclass(frozen=True)
class WorkspaceIndex:
    """Lookup tables mapping Herdr tabs, panes, agents, and interactive slugs."""

    panes_by_tab: Mapping[str, list[JsonObject]]
    agents_by_pane: Mapping[str, str]
    interactive_slugs: Mapping[str, str]


def field_str(row: JsonObject, key: str) -> str:
    val = row.get(key)
    return val if isinstance(val, str) else ""


def tab_interactive_slug(
    tab: JsonObject, panes: Sequence[JsonObject], idx: WorkspaceIndex
) -> str:
    for pane in panes:
        if slug := idx.interactive_slugs.get(field_str(pane, "pane_id")):
            return slug
    for lbl in (field_str(tab, "label"), *(field_str(p, "label") for p in panes)):
        if slug := divisions.interactive_slug_from_label(lbl):
            return slug
    return ""


def _has_leader(panes: Sequence[JsonObject], idx: WorkspaceIndex) -> bool:
    for pane in panes:
        name = idx.agents_by_pane.get(field_str(pane, "pane_id"), "")
        if name == "oversee" or name.startswith("ovr-"):
            return True
    return False


def primary_tab_label(ws_label: str, tab: JsonObject, idx: WorkspaceIndex) -> str:
    """Keep a leaderless desk's ``-sleeping`` marker; otherwise use the workspace label."""
    asleep = divisions.workspace_tab_label(ws_label, "sleeping")
    panes = idx.panes_by_tab.get(field_str(tab, "tab_id"), ())
    keep = field_str(tab, "label") == asleep and not _has_leader(panes, idx)
    return asleep if keep else ws_label


def pick_primary_tab(
    ws_label: str, non_int: Sequence[JsonObject], idx: WorkspaceIndex
) -> str:
    for tab in non_int:
        tid = field_str(tab, "tab_id")
        if _has_leader(idx.panes_by_tab.get(tid, ()), idx):
            return tid
    for tab in non_int:
        if field_str(tab, "label") == ws_label:
            return field_str(tab, "tab_id")
    return field_str(non_int[0], "tab_id") if non_int else ""


def _cwd_slug(panes: Sequence[JsonObject]) -> str:
    for pane in panes:
        if not (raw := field_str(pane, "cwd").strip()):
            continue
        path = Path(raw)
        name = path.name
        if name.startswith(("dispatch-", "run-")) and path.parent.name == ".worktrees":
            name = path.parent.parent.name
        if slug := divisions.normalize_slug(name, fallback=""):
            return slug
    return ""


def tab_suffix(
    ws_label: str, tab: JsonObject, panes: Sequence[JsonObject], idx: WorkspaceIndex
) -> str:
    for pane in panes:
        agent = idx.agents_by_pane.get(field_str(pane, "pane_id"), "")
        if suffix := divisions.suffix_from_agent(agent):
            return suffix
    raw = field_str(tab, "label")
    if raw and raw not in (ws_label, "projects"):
        trimmed = (
            raw.removeprefix(f"{ws_label}-")
            if raw.startswith(f"{ws_label}-")
            else (raw.split(":", 1)[1] if ":" in raw else raw)
        )
        if suffix := divisions.normalize_slug(trimmed, fallback=""):
            return suffix
    return _cwd_slug(panes) or "worker"
