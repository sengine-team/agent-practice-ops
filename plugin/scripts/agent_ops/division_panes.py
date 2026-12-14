"""Resolve live Herdr pane ownership and local dispatch records."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.division_identity import worker_workspace_labels
from agent_ops.divisions_io import live_workspace_label
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.division_identity import Division


def division_has_pane(
    division: Division,
    pane: str,
    agents: Sequence[JsonObject],
    herdr: Runner,
    dispatches: Path,
) -> bool:
    reply = herdr(["pane", "get", pane])
    payload = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = payload.get("result") if payload is not None else None
    row = result.get("pane") if isinstance(result, JsonObject) else None
    if not isinstance(row, JsonObject) or row.get("pane_id") != pane:
        return False
    workspace = row.get("workspace_id")
    if not isinstance(workspace, str) or not workspace:
        return False
    if live_workspace_label(herdr, workspace) in worker_workspace_labels(division):
        return True
    name = pane_agent_name(agents, pane, workspace)
    return (
        bool(name) and _local_dispatch_division(dispatches, pane, name) == division.name
    )


def pane_agent_name(agents: Sequence[JsonObject], pane: str, workspace: str) -> str:
    name = next(
        (
            row.get("name")
            for row in agents
            if row.get("pane_id") == pane and row.get("workspace_id") == workspace
        ),
        None,
    )
    return name.strip() if isinstance(name, str) else ""


def dispatch_records(folder: Path) -> Iterator[JsonObject]:
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            row = loads_object(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        if row is not None:
            yield row


def _local_dispatch_division(folder: Path, pane: str, name: str) -> object:
    return next(
        (
            row.get("division")
            for row in dispatch_records(folder)
            if row.get("pane") == pane
            and row.get("agent") == name
            and row.get("machine") in (None, "", "local")
        ),
        None,
    )
