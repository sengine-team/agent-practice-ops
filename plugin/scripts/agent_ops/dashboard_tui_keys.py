"""Omarchy navigation for the dashboard terminal client."""

from __future__ import annotations

import curses
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_action_keys import edit_action
from agent_ops.dashboard_tui_state import VIEWS

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_data import DashboardSession

_BACK, _FILTER, _NEXT_PAGE, _OPEN, _PREVIOUS_PAGE, _REFRESH, _EXIT = (
    2,
    6,
    14,
    15,
    16,
    18,
    24,
)


def handle_key(session: DashboardSession, key: int, width: int) -> bool:
    state = session.state
    if key == _EXIT:
        return False
    if state.action is not None:
        edit_action(session, key)
        return True
    if state.filter_text is not None:
        _edit_filter(session, key, state.filter_text)
    elif key == _REFRESH:
        session.refresh()
    elif key == _FILTER:
        state.filter_text = state.query
    elif key == _OPEN:
        _open(session)
    elif key == _NEXT_PAGE:
        session.change_page(1)
    elif key == _PREVIOUS_PAGE:
        session.change_page(-1)
    elif key == _BACK:
        state.focus, state.detail = "list", None
    elif key in (curses.KEY_UP, curses.KEY_DOWN):
        _vertical(session, -1 if key == curses.KEY_UP else 1)
    elif key in (curses.KEY_LEFT, curses.KEY_RIGHT):
        _horizontal(session, -1 if key == curses.KEY_LEFT else 1, width)
    return True


def _open(session: DashboardSession) -> None:
    if session.state.focus == "detail":
        session.review_action()
    else:
        session.open_selected()


def _vertical(session: DashboardSession, step: int) -> None:
    state = session.state
    if state.focus == "detail":
        state.scroll = max(0, state.scroll + step)
    elif session.rows:
        session.select(min(max(0, state.selected_index + step), len(session.rows) - 1))


def _horizontal(session: DashboardSession, step: int, width: int) -> None:
    state = session.state
    if state.detail is not None and width >= 100:
        state.focus = "list" if step < 0 else "detail"
    else:
        state.view = VIEWS[(VIEWS.index(state.view) + step) % len(VIEWS)]
        state.focus, state.detail, state.page = "list", None, 0
        state.selected_id, state.selected_index, state.page_total = None, 0, None
        session.refresh()


def _edit_filter(session: DashboardSession, key: int, text: str) -> None:
    state = session.state
    if key == _BACK:
        state.filter_text = None
    elif key == _OPEN:
        state.filter_text, state.query, state.page = None, text.strip(), 0
        state.focus, state.detail, state.page_total = "list", None, None
        session.refresh()
    elif key in (curses.KEY_BACKSPACE, 127, 8):
        state.filter_text = text[:-1]
    elif 32 <= key < 127 and len(text) < 128:
        state.filter_text = text + chr(key)
