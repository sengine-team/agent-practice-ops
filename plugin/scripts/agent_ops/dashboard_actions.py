"""Coordinate dashboard actions over the canonical decision and hold stores."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import UTC, datetime

from agent_ops._dashboard_action_live import LiveStores
from agent_ops._dashboard_action_requests import (
    Action,
    ActionError,
    ActionStatus,
    Actor,
    Choice,
    DecisionTarget,
    ErrorCode,
    HoldTarget,
    Kind,
    Receipt,
    ReceiptState,
    RouteState,
    StoredAction,
    StoredReceipt,
    Stores,
    parse,
    parse_request_id,
)

__all__ = [
    "Action",
    "ActionError",
    "ActionStatus",
    "Actor",
    "Choice",
    "DecisionTarget",
    "ErrorCode",
    "HoldTarget",
    "Kind",
    "LiveStores",
    "Receipt",
    "RouteState",
    "StoredAction",
    "StoredReceipt",
    "Stores",
    "apply",
    "lookup",
]


def _require_owner(actor: Actor) -> None:
    if actor != "owner":
        raise ActionError("forbidden")


def _check_revision(action: Action, revision: str) -> None:
    if action.expected_revision != revision:
        raise ActionError("stale_revision")


def _record(
    action: Action,
    result_id: str,
    state: ReceiptState,
    now: float,
) -> StoredReceipt:
    committed_at = datetime.fromtimestamp(now, UTC).isoformat().replace("+00:00", "Z")
    receipt = Receipt(
        action.request_id, action.kind, action.target_id, committed_at, result_id, state
    )
    return StoredReceipt(action.fingerprint(), receipt)


def _decision(stores: Stores, action: Action, now: float) -> Receipt:
    with stores.decision_source(action.target_id) as target:
        if target is None:
            raise ActionError("unknown_target")
        if target.state == "closed":
            raise ActionError("already_decided")
        if target.state != "active":
            raise ActionError("forbidden")
        _check_revision(action, target.revision)
        if action.kind in ("decision.close", "decision.defer"):
            state: ReceiptState = (
                "closed" if action.kind == "decision.close" else "deferred"
            )
            disposition = _record(action, action.target_id, state, now)
            stores.save_disposition(action, disposition)
            return disposition.receipt
        answer = action.value
        if action.field == "choice_id":
            choice = next((c for c in target.choices if c.id == action.value), None)
            if choice is None:
                raise ActionError("invalid_input")
            answer = choice.label
        receipt = _record(action, action.target_id, "recorded", now)
        stores.save_answer(answer, receipt)
        return receipt.receipt


def _hold(stores: Stores, action: Action, now: float) -> Receipt:
    key = stores.landing_key(action)
    if key is None:
        raise ActionError("unknown_target")
    with ExitStack() as stack:
        try:
            _ = stack.enter_context(stores.landing_lock(key))
        except BlockingIOError as exc:
            raise ActionError("target_busy") from exc
        _ = stack.enter_context(stores.hold_lock())
        target = stores.hold_target(action)
        if target is None:
            raise ActionError("unknown_target")
        if not target.owner_allowed:
            raise ActionError("forbidden")
        if key != target.landing_key:
            raise ActionError("stale_revision")
        adding = action.kind == "hold.add"
        if adding and target.state == "exists":
            raise ActionError("hold_exists")
        if target.state != ("mergeable" if adding else "open"):
            raise ActionError("stale_revision")
        _check_revision(action, target.revision)
        receipt = _record(
            action, target.result_id, "held" if adding else "released", now
        )
        stores.save_hold(action, receipt)
        return receipt.receipt


def apply(stores: Stores, payload: object, *, actor: Actor, now: float) -> Receipt:
    """Commit one action or return its original receipt on an identical replay."""
    _require_owner(actor)
    action = parse(payload)
    try:
        with stores.decision_lock():
            if (found := stores.find_receipt(action.request_id)) is not None:
                if found.stored.fingerprint != action.fingerprint():
                    raise ActionError("key_reused")
                return found.stored.receipt
            if action.kind in ("hold.add", "hold.release"):
                return _hold(stores, action, now)
            return _decision(stores, action, now)
    except OSError as exc:
        raise ActionError("source_unavailable") from exc


def lookup(stores: Stores, request_id: object, *, actor: Actor) -> ActionStatus:
    """Read the immutable receipt and the independently updated routing status."""
    _require_owner(actor)
    key = parse_request_id(request_id)
    try:
        with stores.decision_lock():
            if (found := stores.find_receipt(key)) is not None:
                return ActionStatus(found.stored.receipt, found.routing_status)
    except OSError as exc:
        raise ActionError("source_unavailable") from exc
    raise ActionError("unknown_request")
