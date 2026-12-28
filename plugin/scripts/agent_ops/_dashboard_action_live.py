"""Bind dashboard operations to the native decision, hold and landing stores."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from typing import TYPE_CHECKING, final

from agent_ops._dashboard_action_holds import HoldStores
from agent_ops._dashboard_action_requests import (
    Action,
    ActionError,
    Choice,
    DecisionTarget,
    Receipt,
    StoredAction,
    StoredReceipt,
    is_object,
)
from agent_ops.decision_dashboard_store import DecisionSourceChanged, DecisionStore

if TYPE_CHECKING:
    from collections.abc import Generator
    from contextlib import AbstractContextManager
    from pathlib import Path

    from agent_ops._dashboard_action_requests import RouteState


def _stored(
    raw: dict[str, object], key: str, route: RouteState | None
) -> StoredAction | None:
    item = raw.get("receipt")
    if not is_object(item):
        raise OSError("invalid dashboard receipt")
    if item.get("request_id") != key:
        return None
    fingerprint = raw.get("fingerprint")
    kind, state = item.get("kind"), item.get("state")
    target, committed, result = (
        item.get(name) for name in ("target_id", "committed_at", "result_id")
    )
    if (
        not isinstance(fingerprint, str)
        or kind
        not in (
            "decision.answer",
            "decision.close",
            "decision.defer",
            "hold.add",
            "hold.release",
        )
        or state not in ("recorded", "closed", "deferred", "held", "released")
        or not isinstance(target, str)
        or not isinstance(committed, str)
        or not isinstance(result, str)
    ):
        raise OSError("invalid dashboard receipt")
    return StoredAction(
        StoredReceipt(
            fingerprint, Receipt(key, kind, target, committed, result, state)
        ),
        route,
    )


@final
class LiveStores(HoldStores):
    """Canonical action stores. Each request owns its decision source context."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._decisions = DecisionStore()

    def decision_lock(self) -> AbstractContextManager[None]:
        return self._decisions.decision_lock()

    def find_receipt(self, request_id: str) -> StoredAction | None:
        decision = self._decisions.find_receipt(request_id)
        if decision is not None:
            return _stored(decision[0], request_id, decision[1])
        for hold in self.holds():
            for raw in hold.action_receipts:
                if (found := _stored(raw, request_id, None)) is not None:
                    return found
        return None

    @contextmanager
    def decision_source(self, target_id: str) -> Generator[DecisionTarget | None]:
        try:
            with self._decisions.decision_source(target_id) as target:
                yield (
                    None
                    if target is None
                    else DecisionTarget(
                        target.revision,
                        target.state,
                        tuple(
                            Choice(choice.id, choice.label) for choice in target.choices
                        ),
                    )
                )
        except DecisionSourceChanged as exc:
            raise ActionError("stale_revision") from exc

    def save_answer(self, answer: str, receipt: StoredReceipt) -> None:
        self._decisions.save_answer(answer, asdict(receipt))

    def save_disposition(self, action: Action, receipt: StoredReceipt) -> None:
        try:
            self._decisions.save_disposition(
                asdict(receipt),
                reason=action.value,
                revision=action.expected_revision,
            )
        except PermissionError as exc:
            raise ActionError("forbidden") from exc

    def detail(self, view: str, target_id: str) -> dict[str, object] | None:
        """Read live review details. Canonical locks are taken again at commit."""
        if view == "decisions":
            try:
                with (
                    self.decision_lock(),
                    self._decisions.decision_source(target_id) as target,
                ):
                    if target is None or target.state != "active":
                        return None
                    return {
                        "item": target.detail,
                        "revision": target.revision,
                        "allowed_actions": [
                            "decision.answer",
                            "decision.close",
                            "decision.defer",
                        ],
                    }
            except DecisionSourceChanged:
                return None
        return self.hold_detail(view, target_id)
