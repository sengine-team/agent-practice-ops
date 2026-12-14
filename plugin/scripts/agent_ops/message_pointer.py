"""Type one short inbox pointer into an idle desk whose composer is empty.

This module imports nothing from agent_ops. Its caller in agent_ops.message
supplies the owed-pointer marks, the Herdr lookup and the prompt sender
through ``Desks``. Message routing reuses the same idle-desk gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


class Output(Protocol):
    """What a finished Herdr call left behind."""

    @property
    def returncode(self) -> int: ...
    @property
    def stdout(self) -> str: ...


type HerdrRun = Callable[[list[str]], Output]

_EMPTY_PROMPTS = frozenset({"", "ask codex to do anything"})
_PROMPT_MARKS = frozenset({"\u276f", "\u276d", "\u203a", ">"})
_PRIMARY_PROMPTS = frozenset({"\u276f", "\u276d", "\u203a"})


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
    lines = _clean_lines(screen)
    index = _composer_index(lines)
    if index < 0:
        return True
    parts = [lines[index][1:].strip()]
    for line in lines[index + 1 :]:
        if not line or line.startswith("╰") or set(line) <= set("─-╭╰│╮╯═"):
            break
        parts.append(line)
    return " ".join(parts).strip().lower() not in _EMPTY_PROMPTS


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


def agent_text(agent: Mapping[str, object], key: str) -> str:
    value = agent.get(key)
    return value.strip() if isinstance(value, str) else ""


def idle_hold(target: str, agent: Mapping[str, object], herdr: HerdrRun) -> str:
    """Return why ``agent`` must not be typed into now, or "" when it is safe."""
    status = agent_text(agent, "agent_status").lower() or "unknown"
    name = agent_text(agent, "name") or target
    if status not in {"idle", "done"}:
        return f"{name} is {status}; held until the pane is idle"
    if agent.get("focused") is True:
        return f"{name} is focused; held until the composer is idle"
    screen = herdr(["agent", "read", name, "--source", "visible"])
    if screen.returncode != 0:
        return f"{name} composer could not be read; held until it is empty"
    if draft_in_composer(screen.stdout):
        return f"{name} has a draft in the composer; held until it is empty"
    return ""


@dataclass(frozen=True)
class Desks[R: HerdrRun]:
    """What ``flush`` needs from its caller: pointer marks, Herdr lookup, prompting."""

    owed: Callable[[], Mapping[str, str]]
    unread: Callable[[str], int]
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


def pointer_text(queue: str, count: int) -> str:
    return (
        f"Agent Ops: {count} unread inbox notice(s) for `{queue}`. "
        f"Run `agent-ops handoff list --division {queue} --inbox`, act on each, "
        "and record receipt with `agent-ops handoff ack ID`."
    )


def _type_pointer[R: HerdrRun](
    desks: Desks[R], queue: str, desk: str, count: int
) -> PointerResult:
    found = desks.resolve(desk, desks.herdr)
    if found is None:
        return PointerResult(queue, desk, False, f"no Herdr agent matched {desk!r}")
    agent, target_herdr, _machine = found
    name = agent_text(agent, "name") or desk
    hold = idle_hold(name, agent, target_herdr)
    if not hold and agent.get("interactive_ready") is not True:
        hold = f"{name} is not interactive-ready; held until it is"
    if hold:
        return PointerResult(queue, name, False, hold)
    mark = desks.mark(queue)
    try:
        mark.unlink()
    except FileNotFoundError:
        return PointerResult(queue, name, False, "another delivery typed it")
    if error := desks.prompt(target_herdr, name, pointer_text(queue, count)):
        _ = mark.write_text(desk, encoding="utf-8")
        return PointerResult(queue, name, False, error)
    return PointerResult(queue, name, True, f"typed inbox pointer into {name}")


def flush[R: HerdrRun](desks: Desks[R], only: str = "") -> list[PointerResult]:
    """Type owed pointers into idle, empty desks; keep the rest owed."""
    results: list[PointerResult] = []
    for queue, desk in desks.owed().items():
        if only and queue != only:
            continue
        if count := desks.unread(queue):
            results.append(_type_pointer(desks, queue, desk or queue, count))
        else:
            desks.mark(queue).unlink(missing_ok=True)
    return results


def summary(result: PointerResult) -> str:
    if result.typed:
        return result.detail
    return f"inbox pointer held for {result.agent}: {result.detail}"
