"""Poll the active terminal view and keep selections stable across samples."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from urllib.parse import quote

from agent_ops import dashboard_tui_state as model
from agent_ops.dashboard_tui_actions import (
    draft_for,
    receipt_note,
    review_changed,
    submit,
)
from agent_ops.dashboard_tui_poll import read_rows, restore_selection
from agent_ops.dashboard_tui_transport import (
    ActionRejected,
    CredentialsRejected,
    DashboardError,
    RevisionConflict,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.dashboard_tui_transport import DashboardClient


class DashboardSession:
    def __init__(
        self,
        reader: DashboardClient,
        *,
        state: model.DashboardState | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.reader: DashboardClient = reader
        self.state: model.DashboardState = state or model.DashboardState()
        self.clock: Callable[[], float] = clock
        self.rows: list[tuple[str, model.JsonMap]] = []
        self.last_poll: float = float("-inf")

    def select(self, index: int) -> None:
        self.state.selected_index = index
        self.state.selected_id = model.identifier(self.rows[index][1])

    def refresh(self) -> None:
        try:
            self.rows, self.state.sources, self.state.page_total = read_rows(
                self.reader, self.state.view, self.state.query, self.state.page
            )
        except DashboardError as exc:
            self._record_failure(exc)
        else:
            if self.state.action is None:
                self.state.error = ""
            restore_selection(self.state, self.rows)
        finally:
            self.last_poll = self.clock()

    def _record_failure(self, exc: DashboardError) -> None:
        self.state.error = str(exc)
        if isinstance(exc, CredentialsRejected):
            self.rows.clear()
            self.state = model.DashboardState(view=self.state.view, error=str(exc))

    def open_selected(self) -> None:
        if not self.rows:
            return
        route, row = self.rows[self.state.selected_index]
        target = row.get("id")
        if isinstance(linked := row.get("route"), str):
            route = linked
        try:
            if isinstance(target, str):
                reply = self.reader.get(f"/{route}/{quote(target, safe='')}")
                row = model.mapping(reply.get("data"))
        except DashboardError as exc:
            self._record_failure(exc)
            return
        self.state.detail = row
        self.state.detail_route = route
        self.state.focus = "detail"
        self.state.scroll = 0
        if route in {"decisions", "holds", "runs"} and row.get("allowed_actions"):
            self.begin_action()

    def begin_action(self) -> None:
        detail = self.state.detail
        if detail is None:
            return
        self.state.action = draft_for(detail)
        self.state.error = (
            "" if self.state.action else "This item has no available action."
        )

    def review_action(self) -> None:
        detail, route = self.state.detail, self.state.detail_route
        target = model.mapping(detail.get("item")).get("id") if detail else None
        if not isinstance(route, str) or not isinstance(target, str):
            self.open_selected()
            return
        try:
            self.state.detail = model.mapping(
                self.reader.get(f"/{route}/{quote(target, safe='')}").get("data")
            )
        except DashboardError as exc:
            self._record_failure(exc)
            return
        self.begin_action()

    def submit_action(self) -> None:
        draft = self.state.action
        if draft is None:
            return
        if not draft.value.strip():
            self.state.error = "Enter a value before confirming."
            return
        try:
            receipt = submit(self.reader, draft)
        except RevisionConflict as exc:
            self._conflict(draft, exc)
            return
        except ActionRejected as exc:
            draft.rejected = True
            self.state.error = str(exc)
            return
        except DashboardError as exc:
            self._record_failure(exc)
            return
        self._complete_action(receipt)

    def _conflict(self, draft: model.ActionDraft, error: RevisionConflict) -> None:
        draft.rejected = True
        self.state.error = str(error)
        try:
            detail, replacement = review_changed(
                self.reader, self.state.detail_route or "decisions", draft
            )
        except DashboardError:
            return
        self.state.detail = detail
        if replacement is not None:
            self.state.action = replacement

    def _complete_action(self, receipt: model.JsonMap) -> None:
        state = self.state
        state.action, state.detail, state.detail_route = None, None, None
        state.focus = "list"
        self.refresh()
        state.receipt_note = receipt_note(self.reader, receipt)
        result = receipt.get("state")
        state.detail_note = (
            f"Action {result}." if isinstance(result, str) else "Action recorded."
        )

    def change_page(self, step: int) -> None:
        state = self.state
        if state.view != "decisions":
            return
        page = max(0, state.page + step)
        if page == state.page or (
            state.page_total is not None
            and page * model.DECISION_PAGE_SIZE >= state.page_total
        ):
            return
        state.page, state.selected_id, state.selected_index = page, None, 0
        state.detail, state.detail_route, state.focus = None, None, "list"
        self.refresh()
