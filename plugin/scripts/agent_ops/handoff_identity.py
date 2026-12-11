"""Resolve a resumed handoff recipient from live Herdr registration."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.commands import make_runner
from agent_ops.runs import calling_sessions

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject


def owns_handoff(division: str) -> bool:
    """Verify the receiving leader by session context or live registration."""
    kind, _, recipient = division.partition(":")
    if kind == "dispatch" and recipient:
        return os.environ.get("AGENT_OPS_DISPATCH_ID") == recipient
    if kind == "session" and recipient:
        return recipient in calling_sessions(os.environ)
    if kind == "agent" and recipient:
        return is_live_leader(division)
    if divisions.require_orchestrator(os.environ) is not None:
        return False
    caller = os.environ.get("AGENT_OPS_DIVISION") or os.environ.get(
        "AGENT_RUNS_DIVISION"
    )
    if division == divisions.OVERSEE_DIVISION:
        return (not caller or caller == division) and is_live_leader(division)
    return caller == division if caller else is_live_leader(division)


def _registered(name: str, workspace: str, pane: str, agents: list[JsonObject]) -> bool:
    return any(
        row.get("name") == name
        and row.get("pane_id") == pane
        and row.get("workspace_id") == workspace
        for row in agents
    )


def is_live_leader(division: str) -> bool:
    """Match the caller's pane to the receiving division's active Herdr leader."""
    workspace = os.environ.get("HERDR_WORKSPACE_ID")
    pane = os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not workspace or not pane:
        return False
    herdr = make_runner("herdr", seconds=5.0)
    agents = divisions.live_agents(herdr)
    if division.startswith("agent:"):
        return _registered(division.removeprefix("agent:"), workspace, pane, agents)
    if division == divisions.OVERSEE_DIVISION:
        desk = divisions.oversee_desk(herdr, agents)
        tab = os.environ.get("HERDR_TAB_ID")
        return (
            desk is not None
            and desk.workspace == workspace
            and desk.pane == pane
            and desk.tab == tab
        )
    div = divisions.load_divisions().get(division)
    if div is None:
        return False
    if not _registered(divisions.agent_name(div), workspace, pane, agents):
        return False
    return divisions.live_workspace_label(
        herdr, workspace
    ) in divisions.leader_workspace_labels(div)


def canonical_division(query: str) -> str:
    name = query.strip()
    if not name or name.casefold() == divisions.OVERSEE_DIVISION:
        return name.lower()
    matched = divisions.find_division(name, divisions.load_divisions())
    return matched.name if matched is not None else name
