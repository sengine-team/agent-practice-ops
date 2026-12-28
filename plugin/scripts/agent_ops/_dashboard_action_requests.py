"""Validate and represent dashboard action requests and receipts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, TypeIs
from uuid import UUID

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

type DecisionKind = Literal["decision.answer", "decision.close", "decision.defer"]
type Kind = Literal[DecisionKind, "hold.add", "hold.release"]
type ReceiptState = Literal["recorded", "closed", "deferred", "held", "released"]
type Actor = Literal["owner", "unverified"]
type RouteState = Literal["recorded", "routed", "acknowledged"]
type ErrorCode = Literal[
    "invalid_input",
    "forbidden",
    "unknown_target",
    "unknown_request",
    "stale_revision",
    "already_decided",
    "hold_exists",
    "target_busy",
    "key_reused",
    "source_unavailable",
]

_ERRORS: dict[ErrorCode, tuple[int, str, bool]] = {
    "invalid_input": (400, "The action request is invalid.", False),
    "forbidden": (403, "This action requires verified owner authority.", False),
    "unknown_target": (404, "The action target was not found.", False),
    "unknown_request": (404, "The action receipt was not found.", False),
    "stale_revision": (409, "The target changed. Refresh and review it again.", False),
    "already_decided": (409, "The decision is already closed.", False),
    "hold_exists": (409, "An open hold already covers this target.", False),
    "target_busy": (409, "Landing is in progress. Refresh and try again.", True),
    "key_reused": (409, "This request ID belongs to a different action.", False),
    "source_unavailable": (503, "The action source is unavailable.", True),
}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}", re.ASCII)
_FIELDS = {"request_id", "kind", "target_id", "expected_revision", "input"}


class ActionError(RuntimeError):
    code: ErrorCode
    status: int
    retryable: bool

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        self.status, message, self.retryable = _ERRORS[code]
        super().__init__(message)


@dataclass(frozen=True)
class Action:
    request_id: str
    kind: Kind
    target_id: str
    expected_revision: str
    field: str
    value: str

    def fingerprint(self) -> str:
        fields = (
            self.kind,
            self.target_id,
            self.expected_revision,
            self.field,
            self.value,
        )
        return hashlib.sha256(json.dumps(fields).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Receipt:
    request_id: str
    kind: Kind
    target_id: str
    committed_at: str
    result_id: str
    state: ReceiptState


@dataclass(frozen=True)
class StoredReceipt:
    fingerprint: str
    receipt: Receipt


@dataclass(frozen=True)
class StoredAction:
    stored: StoredReceipt
    routing_status: RouteState | None = None


@dataclass(frozen=True)
class ActionStatus:
    receipt: Receipt
    routing_status: RouteState | None


@dataclass(frozen=True)
class Choice:
    id: str
    label: str


@dataclass(frozen=True)
class DecisionTarget:
    revision: str
    state: Literal["active", "closed", "ineligible"]
    choices: tuple[Choice, ...] = ()


@dataclass(frozen=True)
class HoldTarget:
    landing_key: str
    revision: str
    state: Literal["mergeable", "open", "closed", "exists"]
    owner_allowed: bool
    result_id: str


class Stores(Protocol):
    """Native adapters raise on unavailable stores and propagate lock-body errors.

    Receipt lookup covers both ledgers and the decision archive under the
    decisions.json lock. A decision source must be live and CLI-qualified
    and its revision must bind source, scope, gate and Staff-attested choices.
    Hold the source brief lock through commit. Report moved sources as stale
    and unverifiable sources as unavailable. Save the owner answer for tick routing.

    Resolve release IDs to their native landing lock; raise BlockingIOError
    on contention. Recheck the live target, open holds and CLI authority after
    taking the merge-holds.json lock. Save each mutation and receipt atomically
    in its ledger and preserve all earlier receipts.
    """

    def decision_lock(self) -> AbstractContextManager[None]: ...
    def find_receipt(self, request_id: str) -> StoredAction | None: ...
    def decision_source(
        self, target_id: str
    ) -> AbstractContextManager[DecisionTarget | None]: ...
    def save_answer(self, answer: str, receipt: StoredReceipt) -> None: ...
    def save_disposition(self, action: Action, receipt: StoredReceipt) -> None: ...
    def landing_key(self, action: Action) -> str | None: ...
    def landing_lock(self, key: str) -> AbstractContextManager[None]: ...
    def hold_lock(self) -> AbstractContextManager[None]: ...
    def hold_target(self, action: Action) -> HoldTarget | None: ...
    def save_hold(self, action: Action, receipt: StoredReceipt) -> None: ...


def revision_for(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def parse_request_id(value: object) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ActionError("invalid_input")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise ActionError("invalid_input") from exc
    if parsed.version != 4 or str(parsed) != value.lower():
        raise ActionError("invalid_input")
    return str(parsed)


def is_object(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _id(value: object) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ActionError("invalid_input")
    return value


def _text(value: object, *, exact: bool = False) -> str:
    if not isinstance(value, str) or not (answer := value.strip()):
        raise ActionError("invalid_input")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ActionError("invalid_input") from exc
    if size > 2048:
        raise ActionError("invalid_input")
    return value if exact else answer


def parse(payload: object) -> Action:
    if not is_object(payload) or payload.keys() != _FIELDS:
        raise ActionError("invalid_input")
    request_id = parse_request_id(payload["request_id"])
    target = _id(payload["target_id"])
    revision = _id(payload["expected_revision"])
    kind, data = payload["kind"], payload["input"]
    if not isinstance(kind, str) or not is_object(data) or len(data) != 1:
        raise ActionError("invalid_input")
    if kind == "decision.answer" and "choice_id" in data:
        return Action(
            request_id, kind, target, revision, "choice_id", _id(data["choice_id"])
        )
    if kind == "decision.answer":
        field = "reply"
    elif kind in ("decision.close", "decision.defer", "hold.add"):
        field = "reason"
    elif kind == "hold.release":
        field = "note"
    else:
        raise ActionError("invalid_input")
    return Action(
        request_id,
        kind,
        target,
        revision,
        field,
        _text(data.get(field), exact=field == "reply"),
    )
