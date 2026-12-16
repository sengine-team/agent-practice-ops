"""Curses rendering and polling of the active dashboard view."""

from __future__ import annotations

import curses
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_keys import handle_key
from agent_ops.dashboard_tui_state import VIEWS, mapping

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_data import DashboardSession
    from agent_ops.dashboard_tui_state import JsonMap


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
    status = state.error or state.detail_note
    if state.filter_text is not None:
        status = f"Filter (text, id:ID, usage key=value): {state.filter_text}"
    screen.addstr(1, 0, status[: width - 1])
    split = width >= 100 and state.detail is not None
    list_width = width // 2 if split else width
    if split or state.focus == "list":
        _draw_rows(session, screen, height, list_width)
    if state.detail is not None and (split or state.focus == "detail"):
        left = list_width if split else 0
        fields = list(state.detail.items())[state.scroll : state.scroll + height - 4]
        for index, (key, value) in enumerate(fields):
            screen.addstr(index + 2, left, f"{key}: {value}"[: width - left - 1])
    health = " ".join(
        f"{name}={mapping(value).get('state')}" for name, value in state.sources.items()
    )
    screen.addstr(height - 2, 0, health[: width - 1])
    keys = "Ctrl+O open  Ctrl+B back  Ctrl+F filter  Ctrl+R refresh  Ctrl+X exit"
    screen.addstr(height - 1, 0, keys[: width - 1])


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
        row.get("label") or row.get("title") or row.get("target_id") or row.get("id")
    )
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
            if not handle_key(session, screen.getch(), screen.getmaxyx()[1]):
                return
            if session.clock() - session.last_poll >= 2:
                session.refresh()
    finally:
        curses.noraw()
