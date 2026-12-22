"""Bind dashboard holds to the native hold ledger and landing locks."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agent_ops import merge_holds
from agent_ops._dashboard_action_requests import (
    Action,
    HoldTarget,
    StoredReceipt,
    revision_for,
)
from agent_ops._dashboard_action_scope import LandingScopes

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from pathlib import Path

    from agent_ops._dashboard_action_scope import LandingScope


class HoldStores:
    _landing: LandingScopes
    _hold_file: Path

    def __init__(self, root: Path) -> None:
        self._landing = LandingScopes(root)
        self._hold_file = merge_holds.store_path(root)

    def hold_lock(self) -> AbstractContextManager[None]:
        return merge_holds.hold_lock(self._hold_file)

    def holds(self) -> list[merge_holds.Hold]:
        try:
            return merge_holds.read_store(self._hold_file)
        except (merge_holds.HoldStoreError, ValueError) as exc:
            raise OSError("hold store unavailable") from exc

    def _hold(self, target_id: str) -> merge_holds.Hold | None:
        return next((hold for hold in self.holds() if hold.id == target_id), None)

    def landing_key(self, action: Action) -> str | None:
        hold = self._hold(action.target_id) if action.kind == "hold.release" else None
        if action.kind == "hold.release" and hold is None:
            return None
        scope = self._landing.scope(hold.key if hold else action.target_id)
        return scope.lock if scope else None

    def landing_lock(self, key: str) -> AbstractContextManager[None]:
        return self._landing.lock(key)

    def hold_target(self, action: Action) -> HoldTarget | None:
        if action.kind == "hold.release":
            hold = self._hold(action.target_id)
            return self._release_target(hold) if hold else None
        if (scope := self._landing.scope(action.target_id, review=True)) is None:
            return None
        ident = merge_holds.new_hold(action.target_id, action.value, "owner").id
        return self._add_target(scope, ident)

    def _release_target(self, hold: merge_holds.Hold) -> HoldTarget | None:
        if (scope := self._landing.scope(hold.key)) is None:
            return None
        return HoldTarget(
            scope.lock,
            revision_for(asdict(hold)),
            "open" if hold.released is None else "closed",
            hold.released is not None or merge_holds.release_refusal(hold, {}) is None,
            hold.id,
        )

    def _add_target(self, scope: LandingScope, ident: str) -> HoldTarget:
        revision = scope.revision
        open_hold = any(
            hold.released is None and hold.key in scope.keys for hold in self.holds()
        )
        return HoldTarget(
            scope.lock,
            revision or "",
            "exists" if open_hold else "mergeable" if revision else "closed",
            True,
            ident,
        )

    def save_hold(self, action: Action, receipt: StoredReceipt) -> None:
        now = datetime.fromisoformat(receipt.receipt.committed_at).timestamp()
        if action.kind == "hold.release":
            hold = self._hold(action.target_id)
            if hold is None:
                raise OSError("hold disappeared during commit")
            updated = merge_holds.released_hold(hold, "owner", action.value, now)
        else:
            if self._hold(receipt.receipt.result_id) is not None:
                raise OSError("new hold ID collides with an existing hold")
            updated = merge_holds.Hold(
                receipt.receipt.result_id,
                action.target_id,
                action.value,
                "owner",
                now,
                source="dashboard",
            )
        receipts = (*updated.action_receipts, asdict(receipt))
        merge_holds.write_hold(
            self._hold_file, self.holds(), replace(updated, action_receipts=receipts)
        )

    def hold_detail(self, view: str, target_id: str) -> dict[str, object] | None:
        if view not in {"holds", "runs"}:
            return None
        hold = self._hold(target_id) if view == "holds" else None
        item: dict[str, object] = {"id": target_id}
        if hold is not None:
            target = self._release_target(hold)
            if target is None or not target.owner_allowed or target.state != "open":
                return None
            kind = "hold.release"
            item.update(
                target_id=hold.key,
                reason=hold.reason,
                authority=hold.authority,
                state="open",
                created_at=datetime.fromtimestamp(hold.created, UTC).isoformat(),
            )
        else:
            scope = self._landing.scope(target_id, review=True)
            if (
                scope is None
                or (target := self._add_target(scope, "")).state != "mergeable"
            ):
                return None
            kind = "hold.add"
            item.update(repo=scope.repo, branch=scope.branch)
        return {"item": item, "revision": target.revision, "allowed_actions": [kind]}
