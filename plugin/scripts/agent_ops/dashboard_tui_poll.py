"""Read dashboard lists and preserve selection by stable ID."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import dashboard_tui_state as model

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_transport import DashboardClient

_ROUTES = {
    "overview": ("overview",),
    "work": ("divisions", "workers", "runs", "queue"),
    "decisions": ("decisions", "holds"),
    "usage": ("usage",),
}
_USAGE_FILTERS = {"window", "group", "division", "repo", "role", "model"}


def restore_selection(
    state: model.DashboardState, rows: list[tuple[str, model.JsonMap]]
) -> None:
    jump = state.query[3:].strip() if state.query.startswith("id:") else None
    target = jump or state.selected_id
    for index, (_, row) in enumerate(rows):
        if target is not None and model.identifier(row) == target:
            state.selected_id, state.selected_index = target, index
            state.detail_note = ""
            return
    if target is not None and state.detail is not None:
        state.detail_note = "Selected item left these results."
    elif jump:
        state.detail_note = "Exact ID is outside these results."
    if rows:
        index = min(state.selected_index, len(rows) - 1)
        state.selected_index = index
        if state.detail is None:
            state.selected_id = model.identifier(rows[index][1])


def read_rows(
    reader: DashboardClient, view: str, query: str, page: int = 0
) -> tuple[list[tuple[str, model.JsonMap]], model.JsonMap, int | None]:
    rows: list[tuple[str, model.JsonMap]] = []
    sources = model.JsonMap()
    total: int | None = None
    for route in _ROUTES[view]:
        reply = reader.get(f"/{route}", _filters(route, query, page))
        sources = model.mapping(reply.get("sources"))
        data = model.mapping(reply.get("data"))
        if route == "overview":
            rows.extend(_glance(data))
            rows.append((route, data))
            rows.append(("usage 24h", model.mapping(data.get("usage_24h"))))
        elif model.is_list(items := data.get("items")):
            rows.extend((route, row) for row in items if isinstance(row, model.JsonMap))
            if route == "decisions" and isinstance(value := data.get("total"), int):
                total = value
    return rows, sources, total


def _glance(data: model.JsonMap) -> list[tuple[str, model.JsonMap]]:
    rows: list[tuple[str, model.JsonMap]] = []
    for key, title in (("now_building", "building"), ("waiting_on_you", "waiting")):
        if stale := data.get(f"{key}_stale"):
            rows.append((title, model.JsonMap(label=f"stale: {stale}")))
        items = data.get(key)
        panel = (
            [r for r in items if isinstance(r, model.JsonMap)]
            if model.is_list(items)
            else []
        )
        rows.extend((title, row) for row in panel)
        if not panel:
            empty = "Nothing building" if key == "now_building" else "Nothing needs you"
            rows.append((title, model.JsonMap(label=empty)))
    return rows


def _filters(route: str, query: str, page: int) -> dict[str, str]:
    if route == "usage":
        key, _, value = query.partition("=")
        return {key: value} if key in _USAGE_FILTERS else {}
    if route == "overview":
        return {}
    filters: dict[str, str] = {}
    if query.startswith("division=") and route != "holds":
        filters["division"] = query.removeprefix("division=").strip()
    elif query == "state=deferred" and route == "decisions":
        filters["state"] = "deferred"
    elif query:
        filters["q"] = query.removeprefix("id:").strip()
    if route == "decisions":
        filters.setdefault("state", "pending")
        filters.update(
            limit=str(model.DECISION_PAGE_SIZE),
            offset=str(page * model.DECISION_PAGE_SIZE),
        )
    return filters
