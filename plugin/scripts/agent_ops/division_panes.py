"""Resolve live Herdr pane ownership and local dispatch records."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.commands import make_runner
from agent_ops.division_identity import worker_workspace_labels
from agent_ops.divisions_io import (
    decode_live_agents,
    live_workspace_label,
)
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from agent_ops.commands import Runner
    from agent_ops.division_identity import Division

_RUN_WORKTREE = re.compile(
    r"(.+)/\.worktrees/run-(r-\d{8}-\d{4}-[0-9a-f]{4})-([^/]+)(?:/.*)?"
)
_INACTIVE = frozenset({"", "idle", "done", "exited", "stopped", "unknown"})


def working_runs(agents: Sequence[JsonObject]) -> dict[str, Path]:
    """Map runs with active Herdr workers to their main repository paths."""
    return {run: repo for repo, run, _unit in working_units(agents)}


def working_units(agents: Sequence[JsonObject]) -> Iterator[tuple[Path, str, str]]:
    """Yield the repository, run and unit for each observed active worker."""
    for row in agents:
        if (
            not row.get("pane_id")
            or str(row.get("agent_status") or "").lower() in _INACTIVE
        ):
            continue
        for key in ("cwd", "foreground_cwd"):
            if (match := _RUN_WORKTREE.fullmatch(str(row.get(key) or ""))) and not (
                match[3] == "integration" or match[0].endswith(" (deleted)")
            ):
                yield Path(match[1]), match[2], match[3]


def observe_working_runs(herdr: Runner | None = None) -> frozenset[str] | None:
    """Query live run workers once, preserving an unavailable Herdr result."""
    run = herdr or make_runner("herdr", seconds=5.0)
    agents = decode_live_agents(run(["agent", "list"]))
    return None if agents is None else frozenset(working_runs(agents))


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
    for row in agents:
        if row.get("pane_id") == pane and row.get("workspace_id") == workspace:
            name = row.get("name")
            return name.strip() if isinstance(name, str) else ""
    return ""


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
