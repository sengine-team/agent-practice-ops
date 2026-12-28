"""Edit the active action and keep unacknowledged payloads immutable."""

from __future__ import annotations

import curses
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_actions import next_draft, toggle_answer_input
from agent_ops.dashboard_tui_state import is_list, mapping

if TYPE_CHECKING:
    from agent_ops.dashboard_tui_data import DashboardSession
    from agent_ops.dashboard_tui_state import ActionDraft, DashboardState

_BACK, _NEXT_ACTION, _SAVE, _TOGGLE_ANSWER = 2, 14, 19, 20


def edit_action(session: DashboardSession, key: int) -> None:
    draft = session.state.action
    if draft is None:
        return
    if draft.attempted:
        _retry_or_dismiss(session, key)
        return
    if key == _SAVE:
        session.submit_action()
    elif key == _BACK:
        session.state.action = None
    elif key == _NEXT_ACTION:
        _next_action(session)
    elif key == _TOGGLE_ANSWER:
        _toggle_answer(session)
    elif draft.field == "choice_id":
        _choose(session, key)
    else:
        _edit_text(draft, key)


def _retry_or_dismiss(session: DashboardSession, key: int) -> None:
    draft = session.state.action
    if draft is None:
        return
    if draft.rejected and key == _BACK:
        session.state.action = None
    elif not draft.rejected and key == _SAVE:
        session.submit_action()


def _choose(session: DashboardSession, key: int) -> None:
    if key not in (curses.KEY_UP, curses.KEY_DOWN):
        return
    detail, draft = session.state.detail, session.state.action
    choices = mapping(detail.get("item")).get("choices") if detail else None
    ids = (
        [
            value
            for choice in choices
            if isinstance(value := mapping(choice).get("id"), str)
        ]
        if is_list(choices)
        else []
    )
    if draft is not None and ids:
        step = -1 if key == curses.KEY_UP else 1
        draft.value = ids[(ids.index(draft.value) + step) % len(ids)]


def _next_action(session: DashboardSession) -> None:
    detail, draft = session.state.detail, session.state.action
    if detail is None or draft is None:
        return
    session.state.action = next_draft(detail, draft)


def _toggle_answer(session: DashboardSession) -> None:
    detail, draft = session.state.detail, session.state.action
    if detail is None or draft is None:
        return
    if (replacement := toggle_answer_input(detail, draft)) is not None:
        session.state.action = replacement


def _edit_text(draft: ActionDraft, key: int) -> None:
    if key in (curses.KEY_BACKSPACE, 127, 8):
        draft.value = draft.value[:-1]
    elif 32 <= key < 127:
        _append(draft, chr(key))


def enter_text(state: DashboardState, text: str) -> None:
    draft = state.action
    if draft is not None and not draft.attempted and draft.field != "choice_id":
        _append(draft, text)
    elif state.filter_text is not None and len(state.filter_text) < 128:
        state.filter_text += text


def _append(draft: ActionDraft, text: str) -> None:
    value = draft.value + text
    if len(value.encode("utf-8")) <= 2048:
        draft.value = value
