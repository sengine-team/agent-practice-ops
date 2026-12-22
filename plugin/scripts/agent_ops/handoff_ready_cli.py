"""Handoff ready cli."""

from __future__ import annotations

import os
import sys
from collections import Counter
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    guards_ready_ack,
    handoff_store,
    handoffs,
    owner_direct,
)
from agent_ops import handoffs_deliver as _deliver
from agent_ops import handoffs_orders as _orders
from agent_ops.handoff_delivery_notice import receipt_pending
from agent_ops.handoff_identity import (
    canonical_division,
    may_act,
    valid_handoff_division,
)
from agent_ops.handoff_journal import read_queue
from agent_ops.handoff_migration import Migration, MigrationError
from agent_ops.handoff_records import decode_handoff
from agent_ops.runs import log_event

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def err(text: str) -> None:
    _ = sys.stderr.write(f"agent-ops: {text}\n")


def fail(text: str, code: int = 1) -> int:
    err(text)
    return code


def receivable(
    hid: str, *, ack: bool, direction: owner_direct.OwnerDirection | None = None
) -> handoffs.Handoff | None:
    item = handoffs.find_handoff(hid)
    if item is None:
        err(f"No handoff {hid}.")
    elif ack and not item.inbox and item.delivered is None:
        err(f"Handoff {hid} has not been delivered yet; nothing to acknowledge.")
    elif (item.inbox or ack or hid.startswith(("h-q-", "h-b-"))) and not may_act(
        item.division, direction
    ):
        hint = owner_direct.hint(os.environ, divisions.standing_desk_reason)
        err(f"Only the receiving agent can acknowledge this handoff.{hint}")
        if ack:
            log_event("handoff-ack-refused", handoff=hid, queue=item.division)
    else:
        return item
    return None


def ack_one(
    hid: str, moment: float, direction: owner_direct.OwnerDirection | None = None
) -> handoffs.Handoff | None:
    item = receivable(hid, ack=True, direction=direction)
    if item is None:
        return None
    if not _orders.inbox_ready(item, moment):
        err(f"Handoff {hid} is obsolete or awaiting its dependency.")
        return None
    changes = receipt_pending(item)
    receipt = _deliver.acknowledge_receipt(item, now=moment)
    if receipt is None:
        err(f"No handoff {hid}.")
    elif changes:
        owner_direct.record(direction, "handoff ack", hid)
    return receipt


def ready_division(value: object) -> str | None:
    division = canonical_division(str(value))
    if (
        not division
        or "/" in division
        or not valid_handoff_division(division, inbox=False)
    ):
        return None
    return division


def _pending_notice(item: handoffs.Handoff, division: str) -> bool:
    addressed = item.division == division and item.inbox and not item.after_handoff
    return addressed and item.done is None and item.delivered is None


def ready_rows(
    target: Path, division: str, moment: float
) -> tuple[Sequence[dict[str, object]], dict[str, str], set[str]]:
    migration = Migration(handoff_store.handoffs_dir())
    if migration.pending():
        raise MigrationError("Cannot reconcile during queue migration")
    counts = Counter(item.id for _, item in migration.entries())
    rows = read_queue(target)
    notice_counts = Counter(str(row.get("id")) for row in rows)
    pending = [
        item
        for row in rows
        if (item := decode_handoff(row)) is not None
        and row.get("done") is None
        and row.get("delivered") is None
        and _pending_notice(item, division)
    ]
    checks = guards_ready_ack.reconcile(
        _orders.pending_inbox(pending, moment), division
    )
    for key in checks:
        if counts[key] != 1 or notice_counts[key] != 1:
            checks[key] = "duplicate notice ID"
    return rows, checks, {key for key, reason in checks.items() if not reason}


def write_ready_rows(
    rows: Sequence[dict[str, object]], eligible: set[str], moment: float
) -> None:
    for row in rows:
        if row.get("id") in eligible:
            row["delivered"] = moment
