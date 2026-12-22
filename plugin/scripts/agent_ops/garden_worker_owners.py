"""Garden worker owners."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


def _dispatch_workers(state_dir: Path) -> dict[str, JsonObject | None]:
    workers: dict[str, JsonObject | None] = {}
    for row in divisions.dispatch_records(state_dir / "dispatches"):
        for prefix, field in (("agent", "agent"), ("dispatch", "dispatch_id")):
            if isinstance(value := row.get(field), str) and value:
                queue = f"{prefix}:{value}"
                workers[queue] = None if queue in workers else row
    return workers


def closed_worker_owners(
    state_dir: Path, live_panes: set[str] | None
) -> dict[str, str]:
    """Map inboxes of uniquely identified closed local workers to their divisions."""
    if live_panes is None:
        return {}
    closed: dict[str, str] = {}
    for queue, row in _dispatch_workers(state_dir).items():
        if row is None or row.get("machine") not in (None, "", "local"):
            continue
        pane, owner = row.get("pane"), row.get("division")
        missing = isinstance(pane, str) and bool(pane) and pane not in live_panes
        if missing and isinstance(owner, str) and owner:
            closed[queue] = owner
    return closed
