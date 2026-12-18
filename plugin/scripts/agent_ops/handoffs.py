"""Deterministic file-backed handoff queue from general oversee to division leaders."""

from __future__ import annotations

import time
from contextlib import nullcontext
from typing import TYPE_CHECKING

from agent_ops import desk_hook, division_pause, divisions, inbox_cutover
from agent_ops.handoff_identity import canonical_division as canonical_division
from agent_ops.handoff_journal import MigrationError as MigrationError
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_links import link_task_handoffs as link_task_handoffs
from agent_ops.handoff_migration import Migration, mode
from agent_ops.handoff_records import PRIORITIES as PRIORITIES
from agent_ops.handoff_records import DuplicateHandoffError as DuplicateHandoffError
from agent_ops.handoff_records import Handoff as Handoff
from agent_ops.handoff_records import HandoffInput as HandoffInput
from agent_ops.handoff_records import HandoffPriority as HandoffPriority
from agent_ops.handoff_records import decode_handoff, unique_entry
from agent_ops.handoff_records import elevated_prefix as elevated_prefix
from agent_ops.handoff_records import normalize_priority as normalize_priority
from agent_ops.handoff_records import priority_badge as priority_badge
from agent_ops.handoff_records import priority_prefix as priority_prefix
from agent_ops.handoff_records import priority_rank as priority_rank
from agent_ops.handoff_records import priority_suffix as priority_suffix
from agent_ops.handoff_records import resolve_priority as resolve_priority
from agent_ops.handoff_store import acknowledge as acknowledge
from agent_ops.handoff_store import archived_receipt, refresh_receipt
from agent_ops.handoff_store import division_file as division_file
from agent_ops.handoff_store import duplicate_ids as duplicate_ids
from agent_ops.handoff_store import find_handoff as find_handoff
from agent_ops.handoff_store import handoffs_dir as handoffs_dir
from agent_ops.handoff_store import link_run as link_run
from agent_ops.handoff_store import mark_done as mark_done
from agent_ops.handoff_store import update_handoff as update_handoff

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


paused_divisions = division_pause.paused


def oversee_inbox_fenced() -> bool:
    return inbox_cutover.fenced(inbox_cutover.OVERSEE)


def mark_oversee_owed(
    mark: Path, token: str = "wake", *, state_dir: Path | None = None
) -> bool:
    with divisions.file_lock(handoffs_dir(state_dir) / "queues"):
        if inbox_cutover.fenced(inbox_cutover.OVERSEE, state_dir=state_dir):
            return False
        divisions.atomic_write(mark, token)
        return True


def delivery_target(
    division: str, handoff_id: str
) -> tuple[str, str | None, tuple[str, ...]]:
    oversee = divisions.OVERSEE_DIVISION
    if division == oversee:
        return oversee, None, ()
    loaded = divisions.load_divisions()
    found = divisions.find_division(division, loaded)
    if loaded and found is None:
        msg = f"Unreceivable division `{division}` handoff {handoff_id}:"
        return oversee, None, (msg,)
    target = divisions.agent_name(found or division)
    return target, (found.name if found else division), ()


def find_delivery_notice(
    item: Handoff, make_receipt: Callable[[str, str, str], str]
) -> Handoff | None:
    _, queue, _ = delivery_target(item.division, item.id)
    key = f"handoff:{item.id}"
    for dest in dict.fromkeys((queue or divisions.OVERSEE_DIVISION, item.division)):
        notice = find_handoff(make_receipt(dest, "", key))
        if notice is not None and notice.inbox:
            return notice
    return None


def read_handoffs(path: Path) -> list[Handoff]:
    return [h for r in divisions.read_json_list(path) if (h := decode_handoff(r))]


def recorded_reminder(item: Handoff, moment: float) -> Handoff | None:
    updated = find_handoff(item.id)
    if updated is not None and updated.runs == item.runs and updated.reminded == moment:
        return updated
    return None


def write_handoffs(path: Path, items: list[Handoff]) -> None:
    divisions.write_json_list(path, [item.to_dict() for item in items])


def add_handoff(
    item: HandoffInput,
    *,
    now: float | None = None,
    receipt: str = "",
    state_dir: Path | None = None,
) -> Handoff:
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
    )
    root = handoffs_dir(state_dir)
    target = division_file(canonical, inbox=created.inbox, state_dir=state_dir)
    with divisions.file_lock(root / "queues"), divisions.file_lock(target):
        if created.inbox:
            inbox_cutover.require_unfenced_inbox(canonical, state_dir)
        migration = Migration(root)
        if (prior := unique_entry(migration.entries(), created.id)) is not None:
            path, existing = prior
            if (
                existing.division != canonical
                or not receipt
                or (not oversee and path != target)
            ):
                raise DuplicateHandoffError(created.id)
            return (
                refresh_receipt(path, migration, existing, created)
                if path == target
                else existing
            )
        if (
            receipt
            and created.priority is not None
            and (archived := archived_receipt(target, root, receipt)) is not None
        ):
            return archived
        divisions.write_json_list(target, [*read_queue(target), created.to_dict()])
    _ = desk_hook.wake(canonical, f"handoff {created.id}")
    return created


def list_handoffs(
    division: str | None = None,
    *,
    include_done: bool = False,
    status: str | None = None,
    inbox: bool = False,
    read_only: bool = False,
) -> list[Handoff]:
    status = status or ("all" if include_done else "pending")
    migration = Migration(handoffs_dir())
    with nullcontext() if read_only else divisions.file_lock(migration.journal):
        items = list(migration.entries())
    divs = divisions.load_divisions() if division else {}

    def ok(i: Handoff) -> bool:
        if not i.matches(status, inbox=inbox):
            return False
        if not division or i.division == division:
            return True
        d = divisions.find_desk(i.division.removeprefix("agent:"), divs)
        return d is not None and d.name == division

    return sorted(
        (i for _, i in items if ok(i)),
        key=lambda i: (priority_rank(i.priority), i.created),
    )
