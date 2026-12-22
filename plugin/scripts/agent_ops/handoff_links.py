"""Link dispatched runs to handoffs, and reuse or close handoffs a newer one repeats."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_migration import Migration
from agent_ops.handoff_store import (
    archived_receipt,
    handoffs_dir,
    link_run,
    mark_done,
    update_handoff,
)
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.handoff_records import Handoff
    from agent_ops.jsontypes import JsonObject

type Refile = Callable[[list[JsonObject], Handoff], Handoff | None]

_HANDOFF_ID = re.compile(r"(?<![\w-])h-[0-9a-z]+(?:-[0-9a-z]+)+")


def link_task_handoffs(task: str, dispatch_id: str) -> tuple[str, ...]:
    """Link the dispatch to every queued handoff its task names.

    Without the link a handoff worked through ``agent-ops dispatch`` keeps no
    run and Garden reports it as delivered without action. IDs that name no
    handoff are ignored.
    """
    if not dispatch_id:
        return ()
    linked: list[str] = []
    for hid in dict.fromkeys(_HANDOFF_ID.findall(task)):
        try:
            item = link_run(hid, dispatch_id)
        except (OSError, ValueError):
            continue
        if item is not None:
            linked.append(hid)
    return tuple(linked)


def supersessions_path() -> Path:
    """Ledger of handoffs closed because a newer one replaced them."""
    return handoffs_dir() / "supersessions.jsonl"


def supersede_handoffs(
    division: str, ids: re.Pattern[str], new_id: str, now: float
) -> list[str]:
    """Close open ``division`` handoffs whose ID matches; record ``superseded_by``."""
    olds = [
        item
        for _, item in Migration(handoffs_dir()).entries()
        if item.done is None
        and item.id != new_id
        and item.division == division
        and ids.fullmatch(item.id)
    ]
    closed: list[str] = []
    for item in olds:
        if mark_done(item.id, now=now) is None:
            continue
        row = {
            "id": item.id,
            "division": division,
            "superseded_by": new_id,
            "superseded_at": now,
            "prior_delivered": item.delivered,
        }
        ledger = supersessions_path()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with ledger.open("a", encoding="utf-8") as out:
            _ = out.write(json.dumps(row, sort_keys=True) + "\n")
        closed.append(item.id)
    return closed


def revert_supersession(handoff_id: str) -> bool:
    """Reopen a superseded handoff from its ledger row."""
    ledger = supersessions_path()
    lines = ledger.read_text("utf-8").splitlines() if ledger.exists() else []
    rows = [r for r in map(loads_object, lines) if r and r.get("id") == handoff_id]
    if not rows:
        return False
    prior = rows[-1].get("prior_delivered")
    delivered = float(prior) if isinstance(prior, (int, float)) else None
    reopened = update_handoff(
        handoff_id, lambda h: replace(h, done=None, delivered=delivered)
    )
    return reopened is not None


def reuse_receipt_or_refile(
    migration: Migration,
    target: Path,
    created: Handoff,
    receipt: str,
    refile: Refile | None,
) -> Handoff | None:
    """Return an archived receipt, or the open item ``refile`` updated in place.

    Call it under the queue and ``target`` locks, so the lookup and the write
    are one step for concurrent filers.
    """
    if receipt:
        if created.priority is None:
            return None
        return archived_receipt(target, migration.folder, receipt)
    rows = read_queue(target)
    found = None if refile is None else refile(rows, created)
    if found is not None:
        migration.require_committed(found.id)
        divisions.write_json_list(target, rows)
    return found
