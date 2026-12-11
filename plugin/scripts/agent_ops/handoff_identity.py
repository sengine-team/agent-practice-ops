"""Resolve a resumed handoff recipient from live Herdr registration."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import divisions, wake
from agent_ops.commands import make_runner
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner


def owns_handoff(division: str) -> bool:
    """Verify the receiving leader by session context or live registration."""
    if divisions.require_orchestrator(os.environ) is not None:
        return False
    caller = os.environ.get("AGENT_OPS_DIVISION") or os.environ.get(
        "AGENT_RUNS_DIVISION"
    )
    return caller == division if caller else is_live_leader(division)


def _workspace_label(herdr: Runner, workspace: str) -> object:
    reply = herdr(["workspace", "get", workspace])
    payload = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = payload.get("result") if payload is not None else None
    row = result.get("workspace") if isinstance(result, JsonObject) else None
    if isinstance(row, JsonObject) and row.get("workspace_id") == workspace:
        return row.get("label")
    return None


def is_live_leader(division: str) -> bool:
    """Match the caller's pane to the receiving division's active Herdr leader."""
    workspace = os.environ.get("HERDR_WORKSPACE_ID")
    pane = os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not workspace or not pane:
        return False
    if division == "oversee":
        names = labels = ("oversee", "oversee-runs")
    else:
        div = divisions.load_divisions().get(division)
        if div is None:
            return False
        names = (divisions.agent_name(div),)
        labels = (divisions.workspace_label(div), f"ovr:{div.tag}")

    herdr = make_runner("herdr", seconds=5.0)
    agents = wake.HerdrWakeTransport(herdr=herdr).list_agents()
    if not any(
        row.get("pane_id") == pane
        and row.get("workspace_id") == workspace
        and row.get("name") in names
        for row in agents or ()
    ):
        return False
    return _workspace_label(herdr, workspace) in labels
