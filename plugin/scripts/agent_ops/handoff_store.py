"""Mutable handoff queue operations."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import divisions, handoff_rollout
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_migration import Migration
from agent_ops.handoff_records import Handoff, decode_handoff, unique_entry

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


from agent_ops.handoff_archive_receipt import archived_receipt as archived_receipt
from agent_ops.handoff_archive_receipt import refresh_receipt as refresh_receipt


def handoffs_dir(state_dir: Path | None = None) -> Path:
    """Return the handoff root for the requested Agent Ops state directory."""
    return (divisions.state_path() if state_dir is None else state_dir) / "handoffs"


def division_file(
    division: str, *, inbox: bool = False, state_dir: Path | None = None
) -> Path:
    safe = division.replace("/", "_").strip() or "general"
    if inbox and safe.endswith(".delivery"):
        raise ValueError("Reserved inbox delivery ledger suffix")
    root = handoffs_dir(state_dir)
    folder = root / "inbox" if inbox else root
    return folder / f"{safe}.json"


def update_handoff(
    handoff_id: str,
    change: Callable[[Handoff], Handoff],
    *,
    queue: Path | None = None,
) -> Handoff | None:
    """Apply a queue-local change under the shared queue lock."""
    root = handoffs_dir()
    migration = Migration(root)
    with divisions.file_lock(root / "queues"):
        found = unique_entry(migration.entries(), handoff_id)
        if found is None or (queue is not None and found[0] != queue):
            return None
        path, _ = found
        migration.require_committed(handoff_id)
        with divisions.file_lock(path):
            rows = read_queue(path)
            for row in rows:
                item = decode_handoff(row)
                if item is None or item.id != handoff_id:
                    continue
                updated = change(item)
                if updated != item:
                    row.update(updated.to_dict())
                    divisions.write_json_list(path, rows)
                return updated
    return None


def find_handoff(handoff_id: str) -> Handoff | None:
    """Return the unique handoff, including completed records."""
    migration = Migration(handoffs_dir())
    with divisions.file_lock(migration.journal):
        found = unique_entry(migration.entries(), handoff_id)
    return found[1] if found is not None else None


def find_receipt(division: str, receipt: str) -> Handoff | None:
    """Return ``division``'s handoff filed as ``receipt``, open, done or archived."""
    if (found := find_handoff(receipt)) is not None:
        return found
    target = division_file(division)
    with divisions.file_lock(target):
        return archived_receipt(target, handoffs_dir(), receipt)


def require_open_order(handoff_id: str) -> None:
    """Raise ValueError unless an empty id or an open handoff is named."""
    hid = handoff_id.strip()
    if not hid:
        return
    item = find_handoff(hid)
    if item is None:
        raise ValueError(f"No handoff {hid}.")
    if item.done is not None:
        raise ValueError(f"Handoff {hid} is done; queue a new one to keep building.")


def duplicate_ids() -> set[str]:
    """Find IDs claimed by multiple historical queue records."""
    migration = Migration(handoffs_dir())
    with divisions.file_lock(migration.journal):
        counts = Counter(item.id for _, item in migration.entries())
    return {handoff_id for handoff_id, count in counts.items() if count > 1}


def acknowledge(item: Handoff, *, now: float) -> Handoff | None:
    """Record the first inbox receipt without completing its handoff."""
    return update_handoff(
        item.id,
        lambda current: (
            replace(current, delivered=now) if current.delivered is None else current
        ),
        queue=division_file(item.division, inbox=True),
    )


def mark_done(handoff_id: str, *, now: float | None = None) -> Handoff | None:
    """Mark a handoff complete, retaining its first receipt time."""
    moment = time.time() if now is None else now

    def finish(item: Handoff) -> Handoff:
        if not handoff_rollout.complete(item):
            return item
        return replace(
            item,
            delivered=moment if item.delivered is None else item.delivered,
            done=moment if item.done is None else item.done,
        )

    result = update_handoff(handoff_id, finish)
    return result if result and result.done is not None else None


def clearing_step(raw: JsonObject) -> str:
    """Name the command that moves a delivered handoff toward done."""
    item = decode_handoff(raw)
    if item is None:
        return "next: repair the damaged handoff record"
    if handoff_rollout.complete(item):
        return f"close: agent-ops handoff done {raw.get('id')}"
    if item.damaged_rollout:
        return "next: repair the damaged rollout metadata"
    open_hosts = [
        (host, *handoff_rollout.progress(item, host)) for host in item.live_hosts
    ]
    host, stage, revision = next(
        (row for row in open_hosts if row[1] != "verified"), ("<host>", "", "")
    )
    stages = handoff_rollout.STAGES
    step = stages[stages.index(stage) + 1] if stage else stages[0]
    evidence = "<evidence-json>" if step == "verified" else "<evidence>"
    return (
        f"next: agent-ops handoff rollout {item.id} {host} {step}"
        f" {revision or '<revision>'} {evidence}"
    )


def link_run(handoff_id: str, run_id: str) -> Handoff | None:
    """Link a started run and reset its standing reminder cycle."""

    def link(item: Handoff) -> Handoff:
        if run_id in item.runs:
            return item
        runs = (*item.runs, run_id)
        return replace(item, runs=runs, reminded=None, reminders=0, escalated=False)

    return update_handoff(handoff_id, link)
