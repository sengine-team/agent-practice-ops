"""Poll the active terminal view and keep selections stable across samples."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from urllib.parse import quote

from agent_ops import dashboard_tui_state as model
from agent_ops.dashboard_tui_transport import CredentialsRejected, DashboardError

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.dashboard_tui_transport import DashboardClient

_ROUTES = {
    "overview": ("overview",),
    "work": ("divisions", "workers", "runs", "queue"),
    "decisions": ("decisions", "holds"),
    "usage": ("usage",),
}
_USAGE_FILTERS = {"window", "group", "division", "repo", "role", "model"}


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
            self.rows = self._read_rows()
        except DashboardError as exc:
            self._record_failure(exc)
        else:
            self.state.error = ""
            self._restore_selection()
        finally:
            self.last_poll = self.clock()

    def _record_failure(self, exc: DashboardError) -> None:
        self.state.error = str(exc)
        if isinstance(exc, CredentialsRejected):
            self.rows.clear()
            self.state = model.DashboardState(view=self.state.view, error=str(exc))

    def _restore_selection(self) -> None:
        state = self.state
        state.detail_note = ""
        jump = (
            state.query.removeprefix("id:").strip()
            if state.query.startswith("id:")
            else None
        )
        target = jump or state.selected_id
        for index, (_, row) in enumerate(self.rows):
            if target is not None and model.identifier(row) == target:
                self.select(index)
                return
        if state.detail is not None and target is not None:
            state.detail_note = "Selected item left these results."
        elif jump:
            state.detail_note = "Exact ID is outside these results."
        if self.rows:
            state.selected_index = min(state.selected_index, len(self.rows) - 1)
            if state.detail is None:
                self.select(state.selected_index)

    def _read_rows(self) -> list[tuple[str, model.JsonMap]]:
        rows: list[tuple[str, model.JsonMap]] = []
        for route in _ROUTES[self.state.view]:
            reply = self.reader.get(f"/{route}", _filters(route, self.state.query))
            self.state.sources = model.mapping(reply.get("sources"))
            data = model.mapping(reply.get("data"))
            if route == "overview":
                rows.append((route, data))
                rows.append(("usage 24h", model.mapping(data.get("usage_24h"))))
            else:
                items = data.get("items")
                if model.is_list(items):
                    rows.extend(
                        (route, row) for row in items if isinstance(row, model.JsonMap)
                    )
        return rows

    def open_selected(self) -> None:
        if not self.rows:
            return
        route, row = self.rows[self.state.selected_index]
        target = row.get("active_decision_id" if route == "overview" else "id")
        if route == "overview":
            route = "decisions"
        try:
            if isinstance(target, str):
                reply = self.reader.get(f"/{route}/{quote(target, safe='')}")
                row = model.mapping(reply.get("data"))
        except DashboardError as exc:
            self._record_failure(exc)
            return
        self.state.detail = row
        self.state.focus = "detail"
        self.state.scroll = 0


def _filters(route: str, query: str) -> dict[str, str]:
    if route == "usage":
        key, _, value = query.partition("=")
        return {key: value} if key in _USAGE_FILTERS else {}
    if route == "overview" or not query:
        return {}
    if query.startswith("division=") and route != "holds":
        return {"division": query.removeprefix("division=").strip()}
    return {"q": query.removeprefix("id:").strip()}
