"""Type one short inbox pointer into an idle desk whose composer is empty."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_ops.message_focus_idle import (
    FOCUSED_IDLE_SECONDS as FOCUSED_IDLE_SECONDS,
)
from agent_ops.message_focus_idle import (
    agent_text as agent_text,
)
from agent_ops.message_focus_idle import (
    clear_focus,
    focus_gate,
    ready_focus_state,
    survey_hold,
    unreadable_hold,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


class Output(Protocol):
    @property
    def returncode(self) -> int: ...
    @property
    def stdout(self) -> str: ...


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

type HerdrRun = Callable[[list[str]], Output]


def _composer_index(lines: list[str]) -> int:
    found = [-1, -1]
    for index, stripped in enumerate(lines):
        if stripped[:1] in _PRIMARY_PROMPTS:
            found[0] = index
        elif stripped[:1] in _PROMPT_MARKS:
            found[1] = index
    return found[0] if found[0] >= 0 else found[1]


def _clean_lines(screen: str) -> list[str]:
    return [line.strip().strip("│").strip() for line in screen.splitlines()]


def composer_known(screen: str) -> bool:
    return _composer_index(_clean_lines(screen)) >= 0


def draft_in_composer(screen: str) -> bool:
    lines = _clean_lines(_AGY_STATUS_FOOTER.sub("", screen))
    index = _composer_index(lines)
    if index < 0:
        return True
    parts = [lines[index][1:].strip()]
    for line in lines[index + 1 :]:
        if not line or line.startswith("╰") or set(line) <= set("─-╭╰│╮╯═"):
            break
        parts.append(line)
    text = " ".join(parts).strip().lower()
    return text not in _EMPTY_PROMPTS


_CLAUDE_QUEUE = "Queued · ctrl+enter"


def claude_queued(screen: str, payload: str = "") -> bool:
    """Locate the visible queued entry, matching its text when supplied."""
    lines = _clean_lines(screen)
    index = _composer_index(lines)
    if index < 0 or lines[index][:1] not in ("\u276f", "❭"):
        return False
    queued, marker, _ = "\n".join(lines[index:]).partition("\n" + _CLAUDE_QUEUE)
    typed = "".join(queued[1:].split())
    return bool(marker) and (not payload or typed == "".join(payload.split()))


def force_observed(screen: Output, payload: str, *, retry: bool = False) -> bool:
    if screen.returncode != 0:
        return False
    if claude_queued(screen.stdout):
        return claude_queued(screen.stdout, payload)
    return (
        composer_known(screen.stdout) if retry else not draft_in_composer(screen.stdout)
    )


def idle_hold(
    target: str,
    agent: Mapping[str, object],
    herdr: HerdrRun,
    *,
    focus_state: Path | None = None,
    now: float | None = None,
) -> str:
    """Return why ``agent`` must not be typed into now, or "" when it is safe."""
    status = agent_text(agent, "agent_status").lower() or "unknown"
    name = agent_text(agent, "name") or target
    if status not in {"idle", "done"}:
        clear_focus(focus_state)
        return f"{name} is {status}; held until the pane is idle"
    focused = agent.get("focused") is True
    if focused and focus_state is None:
        return f"{name} is focused; held until the composer is idle"
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0:
        clear_focus(focus_state)
        return unreadable_hold(name, focused=focused)
    draft = draft_in_composer(screen.stdout)
    if hold := survey_hold(name, screen.stdout, draft=draft):
        clear_focus(focus_state)
        return hold
    return focus_gate(name, agent, screen.stdout, focus_state, now)


type UnreadBatch = tuple[tuple[str, ...], str]


@dataclass(frozen=True)
class Desks[R: HerdrRun]:
    owed: Callable[[], Mapping[str, str]]
    unread: Callable[[str], UnreadBatch]
    mark: Callable[[str], Path]
    resolve: Callable[[str, R], tuple[Mapping[str, object], R, str] | None]
    prompt: Callable[[R, str, str], str]
    herdr: R


@dataclass(frozen=True)
class PointerResult:
    queue: str
    agent: str
    typed: bool
    detail: str
    notified: tuple[str, ...] = ()


def pointer_text(queue: str, headline: str) -> str:
    return (
        f"Agent Ops: {headline}. "
        f"Run `agent-ops handoff list --division {queue} --inbox`, act on each, "
        "and record receipt with `agent-ops handoff ack ID ...`."
    )


def _type_pointer[R: HerdrRun](
    desks: Desks[R], queue: str, desk: str
) -> PointerResult | None:
    mark = desks.mark(queue)
    found = desks.resolve(desk, desks.herdr)
    if found is None:
        clear_focus(mark.with_suffix(".focus-idle"))
        return PointerResult(queue, desk, False, f"no Herdr agent matched {desk!r}")
    agent, target_herdr, _machine = found
    name = agent_text(agent, "name") or desk
    ready = agent.get("interactive_ready") is True
    focus_state = ready_focus_state(mark, ready=ready)
    hold = idle_hold(name, agent, target_herdr, focus_state=focus_state)
    if not hold and not ready:
        hold = f"{name} is not interactive-ready; held until it is"
    if hold:
        return PointerResult(queue, name, False, hold)
    batch = desks.unread(queue)
    if not batch[0]:
        return None
    try:
        owed = mark.read_text(encoding="utf-8")
        mark.unlink()
    except FileNotFoundError:
        return PointerResult(queue, name, False, "another delivery typed it")
    if error := desks.prompt(target_herdr, name, pointer_text(queue, batch[1])):
        _ = mark.write_text(owed, encoding="utf-8")
        return PointerResult(queue, name, False, error)
    return PointerResult(
        queue, name, True, f"typed inbox pointer into {name}", batch[0]
    )


def flush[R: HerdrRun](desks: Desks[R], only: str = "") -> list[PointerResult]:
    results: list[PointerResult] = []
    for queue, desk in desks.owed().items():
        if only and queue != only:
            continue
        if (
            desks.unread(queue)[0]
            and (result := _type_pointer(desks, queue, desk or queue)) is not None
        ):
            results.append(result)
        else:
            mark = desks.mark(queue)
            mark.unlink(missing_ok=True)
            mark.with_suffix(".focus-idle").unlink(missing_ok=True)
    return results


def summary(result: PointerResult) -> str:
    return (
        result.detail
        if result.typed
        else f"inbox pointer held for {result.agent}: {result.detail}"
    )
