"""Delivery ledger for the durable inbox: one record per message ID, beside its queue.

Message bodies stay in ``agent_ops.handoffs``. This module owns only delivery
state: which session a message is addressed to, its lease, attempts and state.
It does no host I/O and never reads or types into a pane.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import handoff_store
from agent_ops.inbox_delivery_records import (
    STATES,
    Binding,
    Delivery,
    Ledger,
    LedgerError,
    Origin,
    SchemaError,
    Session,
    State,
    TransitionError,
    read,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.handoff_records import Handoff

from agent_ops.inbox_transitions import GENERATION_MISMATCH as GENERATION_MISMATCH
from agent_ops.inbox_transitions import LEASE_SECONDS as LEASE_SECONDS
from agent_ops.inbox_transitions import MAX_ATTEMPTS as MAX_ATTEMPTS
from agent_ops.inbox_transitions import OPEN_STATES as OPEN_STATES
from agent_ops.inbox_transitions import RETRY_BUDGET_SPENT as RETRY_BUDGET_SPENT
from agent_ops.inbox_transitions import Lease as Lease
from agent_ops.inbox_transitions import accept as accept
from agent_ops.inbox_transitions import acknowledge as acknowledge
from agent_ops.inbox_transitions import allowed as allowed
from agent_ops.inbox_transitions import apply as _apply
from agent_ops.inbox_transitions import edit as _edit
from agent_ops.inbox_transitions import expire as expire
from agent_ops.inbox_transitions import fail as fail
from agent_ops.inbox_transitions import ledger_file as ledger_file
from agent_ops.inbox_transitions import offer as offer

__all__ = [
    "STATES",
    "Delivery",
    "LedgerError",
    "Origin",
    "SchemaError",
    "Session",
    "State",
    "TransitionError",
]

MISSING_RECORD = "missing-record"


def load(queue: str, state_dir: Path | None = None) -> Ledger:
    """Read the ledger; raises SchemaError on an unknown or unreadable schema."""
    return read(ledger_file(queue, state_dir), queue)


def bind_session(
    queue: str,
    host: str,
    session_id: str,
    *,
    enrolled: bool = False,
    state_dir: Path | None = None,
) -> Session:
    """Bind ``session_id`` to the queue, minting the next generation for a new session."""
    now = time.time()
    with _edit(queue, state_dir) as ledger:
        bound = ledger.sessions.get(session_id)
        if bound is None:
            top = max((b.generation for b in ledger.sessions.values()), default=0)
            bound = Binding(host, top + 1, enrolled)
            # Retire the previous binding's pending work under the same queue lock.
            for item in ledger.messages.values():
                if item.session is not None and item.state in OPEN_STATES:
                    _ = _apply(ledger, item.id, "failed", now, GENERATION_MISMATCH)
        elif bound.host != host or ledger.current() != Session(
            bound.host, session_id, bound.generation
        ):
            raise LedgerError(
                "Cannot reactivate an older or different session binding."
            )
        elif bound.enrolled != enrolled:
            bound = replace(bound, enrolled=enrolled)
        ledger.sessions[session_id] = bound
        session = Session(bound.host, session_id, bound.generation)
        # Includes notices an interrupted earlier bind retired but left open.
        superseded = [
            item.id
            for item in ledger.messages.values()
            if item.state == "failed" and item.detail == GENERATION_MISMATCH
        ]
    for message_id in superseded:
        _ = handoff_store.mark_done(message_id, now=now)
    return session


def enrolled(queue: str, state_dir: Path | None = None) -> bool:
    """Whether any session bound to the queue takes hook delivery instead of pointers."""
    ledger = load(queue, state_dir)
    session = ledger.current()
    return bool(session and ledger.sessions[session.session_id].enrolled)


def record_queued(
    queue: str,
    message_id: str,
    origin: Origin,
    *,
    now: float,
    state_dir: Path | None = None,
) -> Delivery:
    """Record a persisted message once; a repeat for the same ID returns the first record."""
    with _edit(queue, state_dir) as ledger:
        if (known := ledger.messages.get(message_id)) is not None:
            return known
        found = _handoff_exists(message_id)
        item = Delivery(
            id=message_id,
            sender=origin.sender,
            provenance=origin.provenance,
            receipt=origin.receipt,
            session=ledger.current(),
            queued=now,
            state="queued" if found else "failed",
            last_event=now,
            detail="" if found else MISSING_RECORD,
        )
        ledger.messages[message_id] = item
        return item


def _handoff_exists(message_id: str) -> bool:
    return handoff_store.find_handoff(message_id) is not None


def pointer_allowed(queue: str, state_dir: Path | None = None) -> bool:
    """A broken delivery ledger is never permission to type a pointer."""
    try:
        return not enrolled(queue, state_dir)
    except (OSError, LedgerError, ValueError):
        return False


def track_notice(
    item: Handoff, origin: Origin, *, state_dir: Path | None = None
) -> bool:
    """Select one delivery path for a newly persisted or retried wake."""
    queue = item.division
    if not ledger_file(queue, state_dir).exists():
        return False
    with _edit(queue, state_dir) as ledger:
        session = ledger.current()
        if session is None or not ledger.sessions[session.session_id].enrolled:
            return False
        if (
            item.id not in ledger.messages
            and item.delivered is None
            and item.done is None
        ):
            ledger.messages[item.id] = Delivery(
                id=item.id,
                sender=origin.sender,
                provenance=origin.provenance,
                receipt=origin.receipt,
                session=session,
                queued=item.created,
                state="queued",
                last_event=item.created,
            )
        return True


def receive(item: Handoff, session_id: str, *, now: float) -> Handoff | None:
    """Acknowledge the message first. Retry can safely finish an interrupted ledger write."""
    queue = item.division
    if not ledger_file(queue).exists():
        return handoff_store.acknowledge(item, now=now)
    with _edit(queue, None) as ledger:
        notice = ledger.messages.get(item.id)
        if notice is not None and notice.state != "acknowledged":
            current = ledger.current()
            # A failed notice may name a retired session; the current one takes it over.
            if (
                current is None
                or current.session_id != session_id
                or current.host != "claude"
                or (notice.state != "failed" and current != notice.session)
            ):
                raise LedgerError(
                    "Only the bound Claude receiver can acknowledge this notice."
                )
        saved = handoff_store.acknowledge(item, now=now)
        if (
            saved is not None
            and saved.delivered is not None
            and notice is not None
            and notice.state != "acknowledged"
        ):
            _ = _apply(ledger, item.id, "acknowledged", now)
        return saved
