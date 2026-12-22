"""Handoff create."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import desk_hook, divisions, inbox_cutover
from agent_ops.handoff_identity import canonical_division
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_links import (
    Refile,
    reuse_receipt_or_refile,
)
from agent_ops.handoff_migration import Migration, mode
from agent_ops.handoff_records import (
    DuplicateHandoffError,
    Handoff,
    HandoffInput,
    unique_entry,
)
from agent_ops.handoff_store import (
    division_file,
    handoffs_dir,
    refresh_receipt,
)

if TYPE_CHECKING:
    from pathlib import Path


def _receipt_conflicts(
    existing: Handoff, created: Handoff, *, archived: bool = False
) -> bool:
    if existing.damaged_rollout or existing.division != created.division:
        return True
    if (
        archived or created.live_checks
    ) and created.live_checks != existing.live_checks:
        return True
    return bool(
        (archived or created.live_hosts) and created.live_hosts != existing.live_hosts
    )


def _check_archived(receipt: str, reused: Handoff, created: Handoff) -> None:
    if receipt and _receipt_conflicts(reused, created, archived=True):
        raise DuplicateHandoffError(created.id)


def _assign_id(migration: Migration, created: Handoff) -> Handoff:
    """Choose an unused generated ID while holding the queues lock."""
    for attempt in range(8):
        if attempt:
            created = replace(created, id=divisions.make_id("h", created.created))
        if unique_entry(migration.entries(), created.id) is None:
            return created
    raise DuplicateHandoffError(created.id)


def add_handoff(
    item: HandoffInput,
    *,
    now: float | None = None,
    receipt: str = "",
    state_dir: Path | None = None,
    refile: Refile | None = None,
) -> Handoff:
    """Queue a handoff; without a receipt, ``refile`` may reuse an open match."""
    moment = time.time() if now is None else now
    canonical = canonical_division(item.division, allow_desk=item.inbox)
    oversee = canonical == divisions.OVERSEE_DIVISION
    created = Handoff(
        canonical,
        item.title.strip(),
        item.message.strip(),
        id=receipt or divisions.make_id("h", moment),
        created=moment,
        repo=item.repo.strip(),
        run_length=item.run_length.strip(),
        inbox=item.inbox or (oversee and mode() == "inbox"),
        after_handoff=item.after_handoff,
        priority=item.priority,
        decision_notice=item.decision_notice,
        live_hosts=item.live_hosts,
        live_checks=item.live_checks,
    )
    root = handoffs_dir(state_dir)
    target = division_file(canonical, inbox=created.inbox, state_dir=state_dir)
    with divisions.file_lock(root / "queues"), divisions.file_lock(target):
        if created.inbox:
            inbox_cutover.require_unfenced_inbox(canonical, state_dir)
        migration = Migration(root)
        if not receipt:
            created = _assign_id(migration, created)
        elif (prior := unique_entry(migration.entries(), receipt)) is not None:
            path, existing = prior
            if (not oversee and path != target) or _receipt_conflicts(
                existing, created
            ):
                raise DuplicateHandoffError(created.id)
            if path != target:
                return existing
            return refresh_receipt(path, migration, existing, created)
        merge = None if created.live_hosts else refile
        reused = reuse_receipt_or_refile(migration, target, created, receipt, merge)
        if reused is not None:
            _check_archived(receipt, reused, created)
            return reused
        divisions.write_json_list(target, [*read_queue(target), created.to_dict()])
    _ = desk_hook.wake(canonical, f"handoff {created.id}")
    return created
