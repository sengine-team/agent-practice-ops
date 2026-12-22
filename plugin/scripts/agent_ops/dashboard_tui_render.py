"""Curses rendering and polling of the active dashboard view."""

from __future__ import annotations

import curses
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_action_keys import enter_text
from agent_ops.dashboard_tui_form import draw_form
from agent_ops.dashboard_tui_keys import handle_key
from agent_ops.dashboard_tui_state import VIEWS, mapping

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_data import DashboardSession
    from agent_ops.dashboard_tui_state import DashboardState, JsonMap


def draw(session: DashboardSession, screen: curses.window) -> None:
    height, width = screen.getmaxyx()
    screen.erase()
    if height < 12 or width < 40:
        screen.addstr(0, 0, "Resize to 40x12 or larger."[: width - 1])
    else:
        _draw_view(session, screen, height, width)
    screen.refresh()


def _draw_view(
    session: DashboardSession, screen: curses.window, height: int, width: int
) -> None:
    state = session.state
    tabs = "  ".join(
        view.upper() if view == state.view else view.title() for view in VIEWS
    )
    screen.addstr(0, 0, tabs[: width - 1])
    screen.addstr(1, 0, _status(state)[: width - 1])
    if state.action is not None:
        draw_form(state, screen, height, width)
    else:
        _draw_inventory(session, screen, height, width)
    health = " ".join(
        f"{name}={mapping(value).get('state')}" for name, value in state.sources.items()
    )
    screen.addstr(height - 2, 0, health[: width - 1])
    keys = "Ctrl+O open/review  Ctrl+B back  Ctrl+F filter  Ctrl+R refresh  Ctrl+X exit"
    screen.addstr(height - 1, 0, keys[: width - 1])


def _draw_inventory(
    session: DashboardSession, screen: curses.window, height: int, width: int
) -> None:
    state = session.state
    split = width >= 100 and state.detail is not None
    list_width = width // 2 if split else width
    if split or state.focus == "list":
        _draw_rows(session, screen, height, list_width)
    if state.detail is not None and (split or state.focus == "detail"):
        _draw_detail(state, screen, list_width if split else 0, height, width)


def _status(state: DashboardState) -> str:
    if state.filter_text is not None:
        return f"Filter (text, id:ID, usage key=value): {state.filter_text}"
    if state.action is not None and not state.error:
        return f"Review {state.action.kind}. Ctrl+S confirms. Ctrl+B cancels."
    return state.error or state.detail_note


def _draw_detail(
    state: DashboardState, screen: curses.window, left: int, height: int, width: int
) -> None:
    detail = state.detail
    if detail is None:
        return
    fields = list(detail.items())[state.scroll : state.scroll + height - 4]
    for index, (key, value) in enumerate(fields):
        screen.addstr(index + 2, left, f"{key}: {value}"[: width - left - 1])


def _draw_rows(
    session: DashboardSession, screen: curses.window, height: int, width: int
) -> None:
    state = session.state
    first = max(0, state.selected_index - height + 5)
    visible = session.rows[first : first + height - 4]
    for index, (source, row) in enumerate(visible):
        marker = ">" if index + first == state.selected_index else " "
        line = f"{marker} {source}: {_label(row)}"
        screen.addstr(index + 2, 0, line[: width - 1])


def _label(row: JsonMap) -> str:
    value = (
        row.get("label")
        or row.get("title")
        or row.get("question")
        or row.get("target_id")
        or row.get("id")
    )
    if "route" in row:
        extra = (row.get(k) for k in ("division", "repo", "state", "age"))
        value = " · ".join(str(v) for v in (value, *extra) if v)
    if "active_decision_id" in row:
        return (
            f"Active decision: {row['active_decision_id']}  Fleet: {row.get('counts')}"
        )
    return str(value or row)


def run(session: DashboardSession, screen: curses.window) -> None:
    screen.keypad(True)
    curses.raw()
    try:
        session.refresh()
        screen.timeout(100)
        while True:
            draw(session, screen)
            if not _read_key(session, screen):
                return
            if session.clock() - session.last_poll >= 2:
                session.refresh()
    finally:
        curses.noraw()


def _read_key(session: DashboardSession, screen: curses.window) -> bool:
    try:
        key = screen.get_wch()
    except curses.error:
        return True
    if isinstance(key, str) and key.isprintable():
        enter_text(session.state, key)
        return True
    return handle_key(
        session, ord(key) if isinstance(key, str) else key, screen.getmaxyx()[1]
    )
