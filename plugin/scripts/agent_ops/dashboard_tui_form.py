"""Render the live action scope and the active confirmation input."""

from __future__ import annotations

from textwrap import wrap
from typing import TYPE_CHECKING

from agent_ops.dashboard_tui_state import is_list, mapping

if TYPE_CHECKING:
    import curses

    from agent_ops.dashboard_tui_state import ActionDraft, DashboardState, JsonMap


def draw_form(
    state: DashboardState, screen: curses.window, height: int, width: int
) -> None:
    action, detail = state.action, state.detail
    if action is None or detail is None:
        return
    item, size = mapping(detail.get("item")), width - 1
    lines = _scope(item, action.target_id, size)
    for index, line in enumerate(lines[: height - 7]):
        screen.addstr(index + 2, 0, line[:size])
    screen.addstr(height - 5, 0, _input(item, action)[:size])
    if action.attempted:
        screen.addstr(height - 4, 0, action.request_id[:size])
    screen.addstr(height - 3, 0, _controls(action)[:size])


def _scope(item: JsonMap, target: str, size: int) -> list[str]:
    names = ("division", "repo", "priority", "branch", "target_id", "gate")
    scope = [str(value) for name in names if (value := item.get(name))]
    question = item.get("question") or item.get("reason") or item.get("title") or target
    context = item.get("context") or item.get("summary")
    recommendation = item.get("recommendation")
    lines = [
        f"Target: {target}",
        f"Scope: {' · '.join(scope)}",
        *wrap(str(question), size),
    ]
    if context:
        lines.extend(wrap(f"Context: {context}", size))
    if recommendation:
        lines.extend(wrap(f"Recommendation: {recommendation}", size))
    return lines


def _input(item: JsonMap, action: ActionDraft) -> str:
    choices = item.get("choices")
    if action.field == "choice_id" and is_list(choices):
        for row in choices:
            choice = mapping(row)
            if choice.get("id") == action.value:
                return f"Choice: {choice.get('label')}"
    return f"{action.field}: {action.value or 'Enter a value'}"


def _controls(action: ActionDraft) -> str:
    if action.rejected:
        return "Ctrl+B back to re-review"
    if action.attempted:
        return "Ctrl+S checks receipt and retries"
    actions = "Ctrl+N changes action"
    if action.kind == "decision.answer":
        actions = f"{actions} · Ctrl+T choice/reply"
    return f"Ctrl+S confirms · Ctrl+B cancels · {actions}"
