"""Read Herdr pane inventory and close superseded overseer panes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import Runner

_STALE_STATUSES = frozenset({"", "unknown", "exited", "stopped"})


def _herdr_result(herdr: Runner, args: Sequence[str]) -> JsonObject:
    res = herdr(args)
    raw = loads_object(res.stdout) if res.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    return result if isinstance(result, JsonObject) else JsonObject()


def agent_is_idle_ready(herdr: Runner, name: str) -> bool:
    """True when ``herdr agent get`` reports an interactive-ready idle/done agent."""
    agent = _herdr_result(herdr, ["agent", "get", name]).get("agent")
    return (
        isinstance(agent, JsonObject)
        and agent.get("agent_status") in ("idle", "done")
        and agent.get("interactive_ready") is True
    )


def herdr_rows(herdr: Runner, args: Sequence[str], key: str) -> list[JsonObject]:
    rows = _herdr_result(herdr, args).get(key)
    return [r for r in rows if isinstance(r, JsonObject)] if is_list(rows) else []


def tab_label_map(herdr: Runner, ws_id: str) -> dict[str, str]:
    tabs = herdr_rows(herdr, ["tab", "list", "--workspace", ws_id], "tabs")
    return {str(tid): str(r.get("label", "")) for r in tabs if (tid := r.get("tab_id"))}


def close_superseded_panes(
    herdr: Runner, pane_ids: Sequence[str], keep_pane: str = ""
) -> None:
    """Close each pane in ``pane_ids`` except ``keep_pane``."""
    for pane_id in pane_ids:
        if pane_id != keep_pane:
            _ = herdr(["pane", "close", pane_id])


_TAB_LOCS = (("tab", "tab_id"), ("root_pane", "tab_id"), ("workspace", "active_tab_id"))


def created_tab_id(reply: str | JsonObject) -> str:
    parsed = reply if isinstance(reply, JsonObject) else loads_object(reply)
    res = parsed.get("result") if parsed is not None else None
    if not isinstance(res, JsonObject):
        return ""
    for key, fld in _TAB_LOCS:
        node = res.get(key)
        val = node.get(fld) if isinstance(node, JsonObject) else None
        if isinstance(val, str) and val:
            return val
    return ""


def label_pane(
    herdr: Runner, reply: str | JsonObject, pane: str, label: str, *, rename_tab: bool
) -> None:
    if rename_tab and (tab_id := created_tab_id(reply)):
        _ = herdr(["tab", "rename", tab_id, label])
    if pane:
        _ = herdr(["pane", "rename", pane, label])


def is_int_pane(row: JsonObject, tab_labels: dict[str, str]) -> bool:
    vals = (
        tab_labels.get(str(row.get("tab_id", "")), ""),
        str(row.get("tab_label", "")),
        str(row.get("label", "")),
    )
    return any(divisions.is_interactive_label(v) for v in vals)


def prune_stale_oversee_panes(herdr: Runner, ws_id: str, keep_pane: str | None) -> None:
    """Close unfocused agent-less stale/bare-shell tabs in ``ws_id`` besides ``keep_pane``."""
    if not keep_pane:
        return
    others = [
        r
        for r in herdr_rows(herdr, ["pane", "list"], "panes")
        if r.get("workspace_id") == ws_id and r.get("pane_id") != keep_pane
    ]
    if not others:
        return
    tab_labels = tab_label_map(herdr, ws_id)
    skip: set[object] = {keep_pane, None, ""} | {
        a.get("pane_id") for a in herdr_rows(herdr, ["agent", "list"], "agents")
    }
    stale = [
        str(r["pane_id"])
        for r in others
        if r.get("pane_id") not in skip
        and r.get("focused") is not True
        and not is_int_pane(r, tab_labels)
        and str(r.get("agent_status", "")).lower() in _STALE_STATUSES
    ]
    close_superseded_panes(herdr, stale, keep_pane)
