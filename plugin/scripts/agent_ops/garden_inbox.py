"""Detect unread inbox notices with missing local recipients."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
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
        if isinstance(name := row.get("agent"), str) and name:
            workers[name] = None if name in workers else row
    return workers


def _closed_workers(state_dir: Path, run: Runner) -> dict[str, str]:
    workers = _dispatch_workers(state_dir)
    live_panes = _live_panes(run)
    if live_panes is None:
        return {}
    closed: dict[str, str] = {}
    for name, row in workers.items():
        if row is None or row.get("machine") not in (None, "", "local"):
            continue
        pane, owner = row.get("pane"), row.get("division")
        missing = isinstance(pane, str) and bool(pane) and pane not in live_panes
        if missing and isinstance(owner, str) and owner:
            closed[f"agent:{name}"] = owner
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
    state_dir: Path, now: float, obs: set[str], splits: set[str], run: Runner | None
) -> list[str]:
    closed = _closed_workers(state_dir, run) if run is not None else {}
    out: list[str] = []
    for p in sorted((state_dir / "handoffs/inbox").glob("*.json")):
        rows = divisions.read_json_list(p)
        kept = [r for r in rows if r.get("done") is None and r.get("id") not in obs]
        if kept and p.stem.startswith("agent:"):
            splits.add(p.stem)
        owner = closed.get(p.stem)
        unread = sum(r.get("delivered") is None for r in kept)
        if owner and unread:
            out.append(
                f"comms: unread inbox for closed worker [{owner}|{p.stem}] x{unread}"
            )
        elif n := sum(_unacked(r, now) for r in kept):
            out.append(f"comms: unacked inbox >2h [{p.stem}] x{n}")
    return out
