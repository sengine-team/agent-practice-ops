"""Desk wake confirmation."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    paths,
)
from agent_ops.desk_idle import Herdr
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner

from agent_ops.desk_marker_process import pane_tab


def event_seen(token: str) -> bool:
    with paths.events_file().open(encoding="utf-8") as events:
        for line in events:
            entry = loads_object(line)
            if entry is None:
                raise ValueError("unreadable event ledger")
            if entry.get("kind") == "desk-wake" and entry.get("transition") == token:
                return True
    return False


def confirm_leader(run: Runner, div: divisions.Division, rec: JsonObject) -> None:
    snapshot = Herdr.read(run)
    matching = [a for a in snapshot.agents if a.get("name") == rec["agent"]]
    ws, pane = str(rec["workspace"]), str(rec.get("replacement", ""))
    if (
        len(matching) != 1
        or not pane
        or not rec.get("replacement_tab")
        or matching[0].get("pane_id") != pane
        or matching[0].get("workspace_id") != ws
    ):
        raise ValueError("replacement leader uncertain")
    if matching[0].get("agent_status") not in {"idle", "working", "done"} or pane_tab(
        run, ws, pane
    ) != rec.get("replacement_tab"):
        raise ValueError("replacement not ready")
    if snapshot.workspace_ids().get(divisions.workspace_label(div)) != ws:
        raise ValueError("desk workspace changed")
