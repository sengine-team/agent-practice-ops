"""Identify managed recovery panes and recheck their Herdr identity."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.commands import Runner

_RESTING = ("idle", "done")


def recovery_owner(
    row: JsonObject, workspace: str, config: Mapping[str, divisions.Division]
) -> str:
    status = field(row, "agent_status")
    name = field(row, "name")
    if row.get("agent") != "agy" or row.get("interactive_ready") is not True:
        return ""
    if divisions.is_oversee_workspace(workspace):
        return _desk_owner(config, name, workspace) if status in _RESTING else ""
    if status not in (*_RESTING, "working") or not name.startswith(("ao-", "ar-")):
        return ""
    if not divisions.is_worker_workspace(workspace):
        return ""
    return next(
        (
            d.name
            for d in config.values()
            if workspace in divisions.worker_workspace_labels(d)
        ),
        "oversee",
    )


def _desk_owner(
    config: Mapping[str, divisions.Division], name: str, workspace: str
) -> str:
    if name == "oversee" and workspace in ("oversee", "oversee-runs"):
        return "oversee"
    return next(
        (
            d.name
            for d in config.values()
            if name == divisions.agent_name(d)
            and workspace in divisions.leader_workspace_labels(d)
        ),
        "",
    )


def still_current(run: Runner, pane: str, original: JsonObject) -> bool:
    result = run(["agent", "get", pane])
    payload = loads_object(result.stdout) if result.returncode == 0 else None
    envelope = payload.get("result") if payload is not None else None
    current = envelope.get("agent") if isinstance(envelope, JsonObject) else None
    fields = (
        "pane_id",
        "terminal_id",
        "agent",
        "agent_status",
        "state_change_seq",
        "name",
    )
    return (
        isinstance(current, JsonObject)
        and current.get("interactive_ready") is True
        and all(current.get(key) == original.get(key) for key in fields)
    )
