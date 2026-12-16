"""Detect unread inbox notices with missing local recipients."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.commands import Runner

_INBOX_S = 7200.0


def _unacked(row: JsonObject, now: float) -> bool:
    ts = row.get("created")
    if row.get("delivered") is not None or isinstance(ts, bool):
        return False
    return isinstance(ts, (int, float)) and (now - ts) > _INBOX_S


def _dispatch_workers(state_dir: Path) -> dict[str, JsonObject | None]:
    workers: dict[str, JsonObject | None] = {}
    for row in divisions.dispatch_records(state_dir / "dispatches"):
        for prefix, field in (("agent", "agent"), ("dispatch", "dispatch_id")):
            if isinstance(value := row.get(field), str) and value:
                queue = f"{prefix}:{value}"
                workers[queue] = None if queue in workers else row
    return workers


def closed_worker_owners(state_dir: Path, run: Runner | None) -> dict[str, str]:
    """Map inboxes of uniquely identified closed local workers to their divisions."""
    live_panes = _live_panes(run) if run is not None else None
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


def _live_panes(run: Runner) -> set[str] | None:
    reply = run(["pane", "list"])
    raw = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = raw.get("result") if raw is not None else None
    rows = result.get("panes") if isinstance(result, JsonObject) else None
    if not is_list(rows):
        return None
    panes = [r.get("pane_id") if isinstance(r, JsonObject) else None for r in rows]
    ids = {p for p in panes if isinstance(p, str) and p}
    return ids if len(ids) == len(rows) else None


def scan_inboxes(
    state_dir: Path,
    now: float,
    obs: set[str],
    splits: set[str],
    owners: Mapping[str, str],
) -> list[str]:
    out: list[str] = []
    for p in sorted((state_dir / "handoffs/inbox").glob("*.json")):
        rows = divisions.read_json_list(p)
        kept = [r for r in rows if r.get("done") is None and r.get("id") not in obs]
        unread = sum(r.get("delivered") is None for r in kept)
        if unread and p.stem.startswith("agent:"):
            splits.add(p.stem)
        if unread and (owner := owners.get(p.stem)):
            reason = (
                "inbox for closed worker"
                if p.stem.startswith(("agent:", "dispatch:"))
                else "repo inbox outside configured division"
            )
            out.append(f"comms: unread {reason} [{owner}|{p.stem}] x{unread}")
        elif n := sum(_unacked(r, now) for r in kept):
            out.append(f"comms: unacked inbox >2h [{p.stem}] x{n}")
    return out
