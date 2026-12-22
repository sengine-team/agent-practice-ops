"""Detect unread inbox notices with missing local recipients."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match, garden_loop_health, paths, runs, wake
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Container, Mapping
    from pathlib import Path

    from agent_ops.garden_scan import GardenScope


from agent_ops.garden_worker_owners import closed_worker_owners as closed_worker_owners

_INBOX_S = 7200.0
_POINTER_S = 1800.0
# message_screen.SEND_LIMIT; this module reads the state file it writes.
_SEND_LIMIT = 3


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


def _unconfirmed(mark: Path, now: float) -> bool | None:
    """Whether a typed pointer is due an alert; None when none was typed."""
    try:
        row: object = json.loads(
            mark.with_suffix(".typing").read_text(encoding="utf-8"),
            object_pairs_hook=JsonObject,
        )
    except (OSError, ValueError):
        return None
    if not isinstance(row, JsonObject):
        return None
    sends, first = row.get("sends"), row.get("first")
    capped = isinstance(sends, int) and sends >= _SEND_LIMIT
    return capped or (isinstance(first, float) and now - first > _POINTER_S)


def pointer_finding(
    mark: Path, divs: Mapping[str, divisions.Division], now: float
) -> str | None:
    try:
        typed = _unconfirmed(mark, now)
        if typed is None and mark.suffix == ".oversee-owed":
            return None  # Held or switched off: nothing was typed.
        due = now - mark.stat().st_mtime > _POINTER_S if typed is None else typed
        if not due:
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
    state = "stale pointer >30m" if typed is None else "undelivered pointer"
    return f"comms: {state} [{q}] target={target or '?'} ({tag})"


def scan_inboxes(
    state_dir: Path,
    now: float,
    obs: set[str],
    splits: set[str],
    owners: Mapping[str, str],
    *,
    covered: Container[str] = (),
) -> list[str]:
    out: list[str] = []
    for p in sorted((state_dir / "handoffs/inbox").glob("*.json")):
        if p.name.endswith(".delivery.json"):
            continue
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
        elif p.stem not in covered and (n := sum(_unacked(r, now) for r in kept)):
            out.append(f"comms: unacked inbox >2h [{p.stem}] x{n}")
    return out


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
