"""Read a pane's composer, and confirm that typing into it started a turn."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from agent_ops.message_focus_idle import agent_text

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Protocol

    class Output(Protocol):
        @property
        def returncode(self) -> int: ...
        @property
        def stdout(self) -> str: ...

    type Run = Callable[[list[str]], Output]
    type Send[R] = Callable[[R, str, str], str]
    type Resolve[R] = Callable[[str, R], tuple[Mapping[str, object], R, str] | None]

# Delivery visits every desk once a minute, so an unstarted turn must cost little.
CONFIRM_SECONDS = 2.0
_POLL_SECONDS = 0.25

_AGY_AUTO_MODE_PLACEHOLDER = "auto mode: edits & safe commands auto-approved"
_AGY_SHIFT_TAB_PLACEHOLDER = "(shift+tab to cycle)"
_AGY_STATUS_FOOTER = re.compile(r"(?m)^\s*(?:│\s*)?⏵⏵ [^(]*\(shift\+tab to cycle\).*$")
_EMPTY_PROMPTS = frozenset(
    {
        "",
        "ask codex to do anything",
        _AGY_AUTO_MODE_PLACEHOLDER,
        _AGY_SHIFT_TAB_PLACEHOLDER,
        f"{_AGY_AUTO_MODE_PLACEHOLDER} {_AGY_SHIFT_TAB_PLACEHOLDER}",
    }
)
_PROMPT_MARKS = frozenset({"\u276f", "\u276d", "\u203a", ">"})
_PRIMARY_PROMPTS = frozenset({"\u276f", "\u276d", "\u203a"})


def composer_index(lines: list[str]) -> int:
    found = [-1, -1]
    for index, stripped in enumerate(lines):
        if stripped[:1] in _PRIMARY_PROMPTS:
            found[0] = index
        elif stripped[:1] in _PROMPT_MARKS:
            found[1] = index
    return found[0] if found[0] >= 0 else found[1]


def clean_lines(screen: str) -> list[str]:
    return [line.strip().strip("│").strip() for line in screen.splitlines()]


def composer_known(screen: str) -> bool:
    return composer_index(clean_lines(screen)) >= 0


def draft_in_composer(screen: str) -> bool:
    lines = clean_lines(_AGY_STATUS_FOOTER.sub("", screen))
    index = composer_index(lines)
    if index < 0:
        return True
    parts = [lines[index][1:].strip()]
    for line in lines[index + 1 :]:
        if not line or line.startswith("╰") or set(line) <= set("─-╭╰│╮╯═"):
            break
        parts.append(line)
    text = " ".join(parts).strip().lower()
    return text not in _EMPTY_PROMPTS


def _history(screen: str) -> str:
    """The screen above the composer, ignoring how the pane wrapped it."""
    lines = clean_lines(screen)
    return "".join("".join(lines[: max(composer_index(lines), 0)]).split())


def _turn_marks(agent: Mapping[str, object]) -> tuple[object, object]:
    return agent.get("state_change_seq"), agent.get("completion_seq")


def _turn_started[R: Run](
    herdr: R,
    name: str,
    resolve: Resolve[R],
    before: tuple[Mapping[str, object] | None, str, int],
) -> bool:
    """Whether the agent is working, or has finished and left an empty composer."""
    found = resolve(name, herdr)
    agent = found[0] if found else None
    if agent is not None and agent_text(agent, "agent_status").lower() == "working":
        return True
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0 or draft_in_composer(screen.stdout):
        return False
    old, typed, seen = before
    if old is not None and agent is not None and _turn_marks(old) != _turn_marks(agent):
        return True
    return _history(screen.stdout).count(typed) > seen


def confirmed[R: Run](send: Send[R], resolve: Resolve[R]) -> Send[R]:
    """Make ``send`` report an error unless the prompt it types starts a turn."""

    def _send(herdr: R, name: str, text: str) -> str:
        found = resolve(name, herdr)
        screen = herdr(["agent", "read", name, "--source", "visible"]).stdout
        typed = "".join(text.split())
        seen = _history(screen).count(typed)
        before = (found[0] if found else None, typed, seen)
        if error := send(herdr, name, text):
            return error
        deadline = time.monotonic() + CONFIRM_SECONDS
        while not _turn_started(herdr, name, resolve, before):
            if time.monotonic() >= deadline:
                return f"typed into {name} but no turn started; still owed"
            time.sleep(_POLL_SECONDS)
        return ""

    return _send
