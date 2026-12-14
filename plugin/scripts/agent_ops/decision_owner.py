"""Resolve a Herdr pane's owning division from existing metadata."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, loads_object
from agent_ops.runs import load_run

if TYPE_CHECKING:
    from collections.abc import Mapping

_DISPATCH_WORKTREE = re.compile(r"(?:^|/)dispatch-(d-\d{8}-\d{4}-[0-9a-f]{4})(?=/|$)")
_RUN_ID = re.compile(r"r-\d{8}-\d{4}-[0-9a-f]{4}")


def owner_labels(config: Mapping[str, divisions.Division]) -> dict[str, str]:
    return {
        label: div.name
        for div in config.values()
        for label in (
            *divisions.leader_workspace_labels(div),
            *divisions.worker_workspace_labels(div),
        )
    }


def metadata_owner(
    row: JsonObject, workspace: JsonObject, config: Mapping[str, divisions.Division]
) -> str:
    cwd = field(row, "cwd")
    tokens = workspace.get("tokens")
    run_id = field(tokens, "run") if isinstance(tokens, JsonObject) else ""
    if match := _RUN_ID.search(run_id or cwd):
        run = load_run(match[0])
        repo = run.units_repo if run is not None else None
        if repo and (owner := divisions_match.match_local_division(Path(repo), config)):
            return owner.name
    return _dispatch_owner(cwd, field(row, "pane_id"), config)


def _dispatch_owner(
    cwd: str, pane: str, config: Mapping[str, divisions.Division]
) -> str:
    worktrees = _DISPATCH_WORKTREE.findall(cwd)
    if not worktrees:
        return ""
    dispatch_id = worktrees[-1]
    path = divisions.state_path() / "dispatches" / f"{dispatch_id}.json"
    try:
        metadata = loads_object(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "Cannot read dispatch %s: %s", dispatch_id, exc
        )
        return ""
    if metadata is None or metadata.get("pane") != pane:
        return ""
    division = field(metadata, "division")
    repo = field(metadata, "repo")
    if repo and division == Path(repo).name and division not in config:
        owner = divisions_match.match_local_division(Path(repo), config)
        if owner is not None:
            return owner.name
    return division
