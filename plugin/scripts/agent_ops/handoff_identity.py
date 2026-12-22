"""Resolve a resumed handoff recipient from live Herdr registration."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.commands import make_runner
from agent_ops.runs import calling_sessions

if TYPE_CHECKING:
    from agent_ops import owner_direct


def may_act(division: str, direction: owner_direct.OwnerDirection | None) -> bool:
    """Whether the owner directed this, or the caller is the receiving desk."""
    return direction is not None or owns_handoff(division)


def owns_handoff(division: str) -> bool:
    """Verify the receiving leader by session context or live registration."""
    env = os.environ
    kind, _, recipient = division.partition(":")
    if kind == "dispatch" and recipient:
        return env.get("AGENT_OPS_DISPATCH_ID") == recipient
    if kind == "session" and recipient:
        return recipient in calling_sessions(env)
    if (kind == "agent" and recipient) or divisions.desk_tag(division):
        return is_live_leader(division)
    if divisions.require_orchestrator(env) is not None:
        return False
    caller = env.get("AGENT_OPS_DIVISION") or env.get("AGENT_RUNS_DIVISION")
    if division == divisions.OVERSEE_DIVISION:
        return (not caller or caller == division) and is_live_leader(division)
    return caller == division if caller else is_live_leader(division)


def is_live_leader(division: str) -> bool:
    """Match the caller's pane to the receiving division's active Herdr leader."""
    workspace = os.environ.get("HERDR_WORKSPACE_ID")
    pane = os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not workspace or not pane:
        return False
    herdr = make_runner("herdr", seconds=5.0)
    agents = divisions.live_agents(herdr)
    if division == divisions.OVERSEE_DIVISION:
        desk = divisions.oversee_desk(herdr, agents)
        want = (workspace, pane, os.environ.get("HERDR_TAB_ID"))
        return desk is not None and (desk.workspace, desk.pane, desk.tab) == want
    configured = divisions.load_divisions()
    target = division.removeprefix("agent:")
    tag = divisions.desk_tag(target)
    name = divisions.pane_agent_name(agents, pane, workspace) or None
    if tag or target != division:
        div = divisions.find_desk(target, configured, agent_only=not tag)
        div = div or divisions.find_desk(target, configured)
        if div is None:
            return target != division and name == target
    else:
        div = configured.get(division)
    if div is None or divisions.require_orchestrator(os.environ) is not None:
        return False
    ws = divisions.live_workspace_label(herdr, workspace)
    return name == divisions.agent_name(
        div
    ) and ws in divisions.leader_workspace_labels(div)


def canonical_division(query: str, *, allow_desk: bool = False) -> str:
    name = query.strip()
    if not name or name.casefold() == divisions.OVERSEE_DIVISION:
        return name.lower()
    fn = divisions.find_desk if allow_desk else divisions.find_division
    q = name.removeprefix("agent:") if allow_desk else name
    return d.name if (d := fn(q, divisions.load_divisions())) is not None else name


def valid_handoff_division(raw: str, *, inbox: bool) -> bool:
    loaded = divisions.load_divisions()
    ok = not loaded or raw.casefold() == divisions.OVERSEE_DIVISION
    if ok or canonical_division(raw, allow_desk=inbox) in loaded:
        return True
    kind, sep, target = raw.partition(":")
    if not (inbox and sep and target):
        return False
    desk = ":" in target or target.casefold().startswith("ovr-")
    return kind in ("dispatch", "session") or (kind == "agent" and not desk)
