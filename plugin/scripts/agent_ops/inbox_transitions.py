"""Inbox transitions."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops import handoff_store
from agent_ops.inbox_delivery_records import (
    Delivery,
    Ledger,
    LedgerError,
    Session,
    State,
    TransitionError,
    dump,
    read,
)
from agent_ops.runs import atomic_write, file_lock

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path


LEASE_SECONDS = 300.0

MAX_ATTEMPTS = 5

OPEN_STATES: frozenset[State] = frozenset({"queued", "offered", "accepted", "unknown"})

_STEPS: frozenset[tuple[State, State]] = frozenset(
    {
        ("queued", "offered"),
        ("offered", "accepted"),
        ("offered", "unknown"),
        ("accepted", "unknown"),
        ("unknown", "offered"),
    }
)

GENERATION_MISMATCH = "session-generation-mismatch"

RETRY_BUDGET_SPENT = "retry-budget-spent"


def allowed(old: State, new: State) -> bool:
    """Whether the transition table permits ``old`` -> ``new``."""
    if new == "acknowledged":
        # A failed notice was never read, so its receiver may still retire it.
        return old in OPEN_STATES or old == "failed"
    if new == "failed":
        return old in OPEN_STATES
    return (old, new) in _STEPS


def ledger_file(queue: str, state_dir: Path | None = None) -> Path:
    inbox = handoff_store.division_file(queue, inbox=True, state_dir=state_dir)
    return inbox.with_name(f"{inbox.stem}.delivery.json")


@dataclass(frozen=True)
class Lease:
    seconds: float = LEASE_SECONDS
    enrolled_host: str = ""


_DEFAULT_LEASE = Lease()


def offer(
    queue: str,
    session_id: str,
    *,
    now: float,
    lease: Lease = _DEFAULT_LEASE,
    state_dir: Path | None = None,
) -> Delivery | None:
    """Lease the oldest pending message to the session and mark it offered.

    Returns None when the session is unbound, already holds a live lease, or has
    nothing pending. Retries reuse the message ID.
    """
    with edit(queue, state_dir) as ledger:
        _expire(ledger, now)
        bound = ledger.sessions.get(session_id)
        if (
            bound is None
            or bound.lease
            or ledger.current() != Session(bound.host, session_id, bound.generation)
        ):
            return None
        if lease.enrolled_host and (
            not bound.enrolled or bound.host != lease.enrolled_host
        ):
            return None
        for item in sorted(ledger.messages.values(), key=lambda d: (d.queued, d.id)):
            if item.state not in {"queued", "unknown"}:
                continue
            if item.session is not None and item.session.generation != bound.generation:
                ledger.messages[item.id] = _move(
                    item, "failed", now, GENERATION_MISMATCH
                )
                continue
            if item.attempts >= MAX_ATTEMPTS:
                ledger.messages[item.id] = _move(
                    item, "failed", now, RETRY_BUDGET_SPENT
                )
                continue
            taken = replace(
                _move(item, "offered", now),
                session=Session(bound.host, session_id, bound.generation),
                attempts=item.attempts + 1,
                lease_until=now + lease.seconds,
            )
            ledger.messages[item.id] = taken
            ledger.sessions[session_id] = replace(bound, lease=item.id)
            return taken
        return None


def accept(
    queue: str, message_id: str, *, now: float, state_dir: Path | None = None
) -> Delivery:
    """The host reported the offered hook output was taken."""
    with edit(queue, state_dir) as ledger:
        return apply(ledger, message_id, "accepted", now)


def acknowledge(
    queue: str, message_id: str, *, now: float, state_dir: Path | None = None
) -> Delivery:
    """The receiver acknowledged the ID; this alone retires a message."""
    with edit(queue, state_dir) as ledger:
        return apply(ledger, message_id, "acknowledged", now)


def fail(
    queue: str,
    message_id: str,
    detail: str,
    *,
    now: float,
    state_dir: Path | None = None,
) -> Delivery:
    with edit(queue, state_dir) as ledger:
        return apply(ledger, message_id, "failed", now, detail)


def expire(queue: str, *, now: float, state_dir: Path | None = None) -> list[Delivery]:
    """Move every lapsed lease to unknown and release it."""
    with edit(queue, state_dir) as ledger:
        return _expire(ledger, now)


def apply(
    ledger: Ledger, message_id: str, new: State, now: float, detail: str = ""
) -> Delivery:
    item = ledger.messages.get(message_id)
    if item is None:
        msg = f"{message_id} is not in the {ledger.queue} delivery ledger"
        raise LedgerError(msg)
    moved = _move(item, new, now, detail)
    ledger.messages[message_id] = moved
    if moved.lease_until is None:
        _release(ledger, message_id)
    return moved


def _move(item: Delivery, new: State, now: float, detail: str = "") -> Delivery:
    if not allowed(item.state, new):
        msg = f"{item.id}: {item.state} -> {new} is not an allowed transition"
        raise TransitionError(msg)
    keeps_lease = new in {"offered", "accepted"}
    return replace(
        item,
        state=new,
        last_event=now,
        detail=detail,
        lease_until=item.lease_until if keeps_lease else None,
    )


def _expire(ledger: Ledger, now: float) -> list[Delivery]:
    lapsed: list[Delivery] = []
    for item in list(ledger.messages.values()):
        if item.state in {"offered", "accepted"} and (item.lease_until or 0.0) <= now:
            moved = _move(item, "unknown", now)
            ledger.messages[item.id] = moved
            _release(ledger, item.id)
            lapsed.append(moved)
    return lapsed


def _release(ledger: Ledger, message_id: str) -> None:
    for sid, bound in ledger.sessions.items():
        if bound.lease == message_id:
            ledger.sessions[sid] = replace(bound, lease="")


@contextmanager
def edit(queue: str, state_dir: Path | None) -> Generator[Ledger]:
    """Lock, read, yield the ledger and write it back if the block succeeds."""
    path = ledger_file(queue, state_dir)
    with file_lock(path):
        ledger = read(path, queue)
        before = ledger.messages.copy(), ledger.sessions.copy()
        yield ledger
        if before != (ledger.messages, ledger.sessions):
            atomic_write(path, dump(ledger))
