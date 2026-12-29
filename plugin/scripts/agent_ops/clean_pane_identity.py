"""Bind a finished worker pane exactly to its launch, its agent and its checkout."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_idle, clean_sessions
from agent_ops.clean_idle_store import field
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.clean_idle_store import IdleContext
    from agent_ops.commands import Runner

_SAME = ("name", "agent", "pane_id", "workspace_id", "terminal_id", "state_change_seq")


def launch(ctx: IdleContext, did: str) -> JsonObject | None:
    if not did or Path(did).name != did or did in (".", ".."):
        return None
    try:
        return clean_sessions.read_obj(ctx.state_dir / "dispatches" / f"{did}.json")
    except UnicodeError:
        return None


def read_only_repo(ctx: IdleContext, row: JsonObject, agent: JsonObject | None) -> str:
    pid = field(row, "pane_id")
    did = ctx.dispatch_by_pane.get(pid, "")
    found = launch(ctx, did)
    if found is None:
        return ""
    who = field(agent, "name") or field(row, "name")
    checks = (
        found.get("dispatch_id") == did,
        found.get("pane") == pid,
        found.get("machine", "") in ("", "local"),
        not who or found.get("agent") == who,
        found.get("mode") in ("review", "investigate"),
        found.get("write_paths") == [],
    )
    return field(found, "repo") if all(checks) else ""


def exact_launch(
    row: JsonObject, agent: JsonObject, found: JsonObject, did: str
) -> bool:
    name, pid = field(agent, "name"), field(row, "pane_id")
    checks = (
        name.startswith("ao-"),
        found.get("dispatch_id") == did,
        found.get("pane") == pid,
        found.get("machine") in ("", "local"),
        not found.get("launching"),
        found.get("agent") == name,
        agent.get("pane_id") == pid,
        row.get("focused") is False,
        bool(field(agent, "terminal_id")),
        type(agent.get("state_change_seq")) is int,
        agent.get("workspace_id") == row.get("workspace_id"),
    )
    return all(checks)


def same_done_worker(herdr: Runner, row: JsonObject, agent: JsonObject) -> bool:
    result = herdr(["agent", "get", field(row, "pane_id")])
    data = loads_object(result.stdout) if not result.returncode else None
    reply = data.get("result") if data is not None else None
    now = reply.get("agent") if isinstance(reply, JsonObject) else None
    if not isinstance(now, JsonObject):
        return False
    checks = (
        now.get("agent_status") == "done",
        now.get("focused") is False,
        now.get("interactive_ready") is True,
        not (now.get("background_working") or now.get("launch_pending")),
        all(now.get(key) == agent.get(key) for key in _SAME),
        clean_idle.pane_cwds(row, now) == clean_idle.pane_cwds(row, agent),
    )
    return all(checks)
