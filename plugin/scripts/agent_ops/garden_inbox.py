"""Detect unread inbox notices with missing local recipients."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, garden_loop_health, paths, runs, wake

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.garden_scan import GardenScope
    from agent_ops.jsontypes import JsonObject


_INBOX_S = 7200.0
_POINTER_S = 1800.0


def _unacked(row: JsonObject, now: float) -> bool:
    ts = row.get("created")
    if row.get("delivered") is not None or isinstance(ts, bool):
        return False
    return isinstance(ts, (int, float)) and (now - ts) > _INBOX_S


def _only_garden_notices(inbox: Path) -> bool:
    unread = [
        row
        for row in divisions.read_json_list(inbox)
        if row.get("delivered") is None and row.get("done") is None
    ]
    return bool(unread) and all(
        wake.is_garden_escalation(row.get("id"), row.get("message")) for row in unread
    )


def pointer_finding(
    mark: Path, divs: Mapping[str, divisions.Division], now: float
) -> str | None:
    try:
        if (now - mark.stat().st_mtime) <= _POINTER_S:
            return None
        target = mark.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    q = mark.stem
    if _only_garden_notices(mark.parent.parent / "inbox" / f"{q}.json"):
        return None
    cands = (target, q, q.removeprefix("agent:"))
    desk = next((d for c in cands if c and (d := divisions.find_desk(c, divs))), None)
    tag = f"desk {divisions.agent_name(desk)}" if desk else "no desk"
    return f"comms: stale pointer >30m [{q}] target={target or '?'} ({tag})"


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
        kept = [
            r
            for r in rows
            if r.get("done") is None
            and r.get("id") not in obs
            and not wake.is_garden_escalation(r.get("id"), r.get("message"))
        ]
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


def worker_subjects(scope: GardenScope) -> dict[str, set[str]]:
    state = paths.state_dir()
    subjects = garden_loop_health.worker_inventory(
        state,
        divisions.dispatch_records(state / "dispatches"),
        (scope.cutoff, scope.now),
    )
    garden_loop_health.add_run_subjects(
        subjects,
        runs.all_runs(),
        (scope.cutoff, scope.now),
        lambda repo: divisions_match.resolve_division(repo, scope.loaded).name,
    )
    subjects[divisions.OVERSEE_DIVISION].update(subjects.pop("", set()))
    return subjects
