"""Pure target-label planning for managed Herdr workspaces."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent_ops import divisions
from agent_ops import relabel_match as rm

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.jsontypes import JsonObject


def _empty_slugs() -> dict[str, str]:
    return {}


@dataclass(frozen=True)
class HerdrSnapshot:
    workspaces: tuple[JsonObject, ...] = ()
    tabs: tuple[JsonObject, ...] = ()
    panes: tuple[JsonObject, ...] = ()
    agents: tuple[JsonObject, ...] = ()
    interactive_slugs: Mapping[str, str] = field(default_factory=_empty_slugs)


@dataclass(frozen=True)
class RelabelChange:
    kind: Literal["tab", "pane"]
    workspace_id: str
    workspace_label: str
    target_id: str
    current: str
    desired: str


def _dedupe(desired: str, used: set[str]) -> str:
    candidate, num = desired, 2
    while candidate in used:
        candidate, num = f"{desired}-{num}", num + 1
    used.add(candidate)
    return candidate


def _plan_ws_tabs(
    ws_label: str,
    tabs: Sequence[JsonObject],
    idx: rm.WorkspaceIndex,
    *,
    is_oversee: bool,
) -> list[tuple[JsonObject, str]]:
    int_map: dict[str, str] = {}
    non_int: list[JsonObject] = []
    for tab in tabs:
        tid = rm.field_str(tab, "tab_id")
        if slug := rm.tab_interactive_slug(tab, idx.panes_by_tab.get(tid, ()), idx):
            int_map[tid] = divisions.interactive_tab_label(ws_label, slug)
        else:
            non_int.append(tab)
    primary = rm.pick_primary_tab(ws_label, non_int, idx) if is_oversee else ""
    sole, used = not is_oversee and len(tabs) == 1, set[str]()
    planned: list[tuple[JsonObject, str]] = []
    for tab in tabs:
        tid = rm.field_str(tab, "tab_id")
        if tid in int_map:
            raw = int_map[tid]
        elif tid == primary or sole:
            raw = rm.primary_tab_label(ws_label, tab, idx)
        else:
            panes = idx.panes_by_tab.get(tid, ())
            raw = divisions.workspace_tab_label(
                ws_label, rm.tab_suffix(ws_label, tab, panes, idx)
            )
        planned.append((tab, _dedupe(raw, used)))
    return planned


def _workspace_changes(
    ws_id: str,
    ws_label: str,
    planned: Sequence[tuple[JsonObject, str]],
    idx: rm.WorkspaceIndex,
) -> list[RelabelChange]:
    out: list[RelabelChange] = []
    for tab, desired in planned:
        tid, cur = rm.field_str(tab, "tab_id"), rm.field_str(tab, "label")
        if tid and cur != desired:
            out.append(RelabelChange("tab", ws_id, ws_label, tid, cur, desired))
        for pos, pane in enumerate(idx.panes_by_tab.get(tid, ())):
            pid, p_cur = rm.field_str(pane, "pane_id"), rm.field_str(pane, "label")
            want = desired if pos == 0 else f"{desired}-{pos + 1}"
            if pid and p_cur != want:
                out.append(RelabelChange("pane", ws_id, ws_label, pid, p_cur, want))
    return out


def _group(rows: Sequence[JsonObject], key: str) -> dict[str, list[JsonObject]]:
    grouped: dict[str, list[JsonObject]] = {}
    for row in rows:
        if val := rm.field_str(row, key):
            grouped.setdefault(val, []).append(row)
    return grouped


def plan_relabel(snapshot: HerdrSnapshot) -> tuple[RelabelChange, ...]:
    tabs_by_ws = _group(snapshot.tabs, "workspace_id")
    panes_by_tab = _group(snapshot.panes, "tab_id")
    agents = {
        pid: name
        for row in snapshot.agents
        if (pid := rm.field_str(row, "pane_id")) and (name := rm.field_str(row, "name"))
    }
    idx = rm.WorkspaceIndex(panes_by_tab, agents, snapshot.interactive_slugs)
    changes: list[RelabelChange] = []
    for ws in snapshot.workspaces:
        ws_id, ws_label = rm.field_str(ws, "workspace_id"), rm.field_str(ws, "label")
        ws_tabs = tabs_by_ws.get(ws_id, ())
        is_ovr = divisions.is_oversee_workspace(ws_label)
        if not (
            ws_id and ws_tabs and (is_ovr or divisions.is_worker_workspace(ws_label))
        ):
            continue
        planned = _plan_ws_tabs(ws_label, ws_tabs, idx, is_oversee=is_ovr)
        changes.extend(_workspace_changes(ws_id, ws_label, planned, idx))
    return tuple(changes)
