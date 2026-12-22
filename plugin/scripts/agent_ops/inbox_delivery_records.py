"""Delivery ledger records and their schema-v1 JSON file codec."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal, TypeGuard

from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from pathlib import Path

type State = Literal[
    "queued", "offered", "accepted", "acknowledged", "failed", "unknown"
]

SCHEMA_VERSION = 1
STATES: tuple[State, ...] = (
    "queued",
    "offered",
    "accepted",
    "acknowledged",
    "failed",
    "unknown",
)


class LedgerError(Exception):
    """The ledger refused a write."""


class SchemaError(LedgerError):
    """The ledger file has a schema this code does not know."""


class TransitionError(LedgerError):
    """The requested state change is not in the transition table."""


@dataclass(frozen=True)
class Origin:
    """Who queued a message, as the caller of ``wake_agent`` states it, never message text."""

    sender: str
    provenance: str
    receipt: str = ""


@dataclass(frozen=True)
class Session:
    host: str
    session_id: str
    generation: int


@dataclass(frozen=True)
class Binding:
    host: str
    generation: int
    enrolled: bool = False
    lease: str = ""


@dataclass(frozen=True)
class Delivery:
    id: str
    sender: str
    provenance: str
    receipt: str
    session: Session | None
    queued: float
    state: State
    attempts: int = 0
    lease_until: float | None = None
    last_event: float = 0.0
    detail: str = ""


@dataclass
class Ledger:
    queue: str
    messages: dict[str, Delivery]
    sessions: dict[str, Binding]

    def current(self) -> Session | None:
        """The session bound most recently, which owns the newest generation."""
        if not self.sessions:
            return None
        sid, bound = max(self.sessions.items(), key=lambda item: item[1].generation)
        return Session(bound.host, sid, bound.generation)


def read(path: Path, queue: str) -> Ledger:
    """The ledger at ``path``; raises SchemaError rather than guess at an unknown file."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Ledger(queue, {}, {})
    raw = loads_object(text)
    if raw is None or raw.get("schema_version") != SCHEMA_VERSION:
        version = None if raw is None else raw.get("schema_version")
        msg = f"{path}: unsupported delivery ledger schema_version {version!r}; not writing"
        raise SchemaError(msg)
    if raw.get("queue") != queue:
        raise SchemaError(f"{path}: queue identity mismatch")
    try:
        messages = {
            key: _delivery(key, value)
            for key, value in _obj(raw.get("messages")).items()
        }
        sessions = {
            key: _binding(value) for key, value in _obj(raw.get("sessions")).items()
        }
    except (TypeError, ValueError) as error:
        msg = f"{path}: malformed delivery ledger ({error}); not writing"
        raise SchemaError(msg) from error
    return Ledger(queue, messages, sessions)


def dump(ledger: Ledger) -> str:
    body = {
        "schema_version": SCHEMA_VERSION,
        "queue": ledger.queue,
        "messages": {key: _message(value) for key, value in ledger.messages.items()},
        "sessions": {key: asdict(value) for key, value in ledger.sessions.items()},
    }
    return json.dumps(body, indent=2, sort_keys=True) + "\n"


def _message(item: Delivery) -> dict[str, object]:
    fields = asdict(item)
    del fields["id"]
    return fields


def _obj(value: object) -> JsonObject:
    if value is None:
        return JsonObject()
    if not isinstance(value, JsonObject):
        msg = "expected an object"
        raise TypeError(msg)
    return value


def _is_state(value: object) -> TypeGuard[State]:
    return value in STATES


def _str(raw: JsonObject, key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise TypeError(key)
    return value


def _num(raw: JsonObject, key: str) -> float:
    value = raw.get(key, 0.0)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(key)
    return float(value)


def _int(raw: JsonObject, key: str) -> int:
    value = raw.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(key)
    return value


def _delivery(key: str, value: object) -> Delivery:
    raw = _obj(value)
    state = raw.get("state")
    if not _is_state(state):
        raise ValueError(state)
    session = raw.get("session")
    return Delivery(
        id=key,
        sender=_str(raw, "sender"),
        provenance=_str(raw, "provenance"),
        receipt=_str(raw, "receipt"),
        session=None if session is None else _session(_obj(session)),
        queued=_num(raw, "queued"),
        state=state,
        attempts=_int(raw, "attempts"),
        lease_until=None
        if raw.get("lease_until") is None
        else _num(raw, "lease_until"),
        last_event=_num(raw, "last_event"),
        detail=_str(raw, "detail"),
    )


def _session(raw: JsonObject) -> Session:
    return Session(_str(raw, "host"), _str(raw, "session_id"), _int(raw, "generation"))


def _binding(value: object) -> Binding:
    raw = _obj(value)
    return Binding(
        _str(raw, "host"),
        _int(raw, "generation"),
        raw.get("enrolled") is True,
        _str(raw, "lease"),
    )
