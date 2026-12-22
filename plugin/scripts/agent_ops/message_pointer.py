"""Type one short inbox pointer into an idle desk whose composer is empty."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol

from agent_ops import message_screen as screens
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
from agent_ops.message_screen import claude_queued as claude_queued
from agent_ops.message_screen import composer_known as composer_known
from agent_ops.message_screen import draft_in_composer as draft_in_composer
from agent_ops.message_screen import force_observed as force_observed

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


class Output(Protocol):
    @property
    def returncode(self) -> int: ...
    @property
    def stdout(self) -> str: ...


type HerdrRun = Callable[[list[str]], Output]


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
    record: Callable[[str, tuple[str, ...]], object]
    forget: Callable[[str, tuple[str, ...]], object]
    deadline: float = float("inf")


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


def release(
    mark: Path, queue: str, forget: Callable[[str, tuple[str, ...]], object]
) -> None:
    """Undo the watermark of a pointer still unconfirmed, even after a kill."""
    if typing := screens.load_typing(mark.with_suffix(".typing")):
        _ = forget(queue, tuple(typing.ids.split()))


def _read(herdr: HerdrRun, name: str, source: tuple[str, ...] = ("visible",)) -> Output:
    return herdr(["agent", "read", name, "--source", *source])


# Scrollback too, so a long reply does not hide the pointer.
_RECENT = ("recent", "--lines", "1000")


def _sent[R: HerdrRun](
    desks: Desks[R], queue: str, name: str, ids: tuple[str, ...]
) -> PointerResult:
    _ = desks.record(queue, ids)
    mark = desks.mark(queue)
    screens.save_typing(mark.with_suffix(".typing"), None)
    # A late confirmation keeps the mark for notices that arrived since.
    if set(desks.unread(queue)[0]) <= set(ids):
        mark.unlink(missing_ok=True)
    return PointerResult(queue, name, True, f"typed inbox pointer into {name}", ids)


def _wait[R: HerdrRun](
    desks: Desks[R], typing: screens.Typing, name: str, herdr: R
) -> bool:
    deadline = time.monotonic() + screens.WAIT_SECONDS
    while True:
        found = desks.resolve(name, herdr)
        agent = found[0] if found else None
        screen, recent = _read(herdr, name), _read(herdr, name, _RECENT)
        if screens.turn_started(typing, agent, screen, recent):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(screens.POLL_SECONDS)


def _send[R: HerdrRun](
    desks: Desks[R], queue: str, name: str, *, herdr: R, prior: screens.Typing | None
) -> PointerResult | None:
    batch = desks.unread(queue)
    if not batch[0]:
        return None
    state = desks.mark(queue).with_suffix(".typing")
    if time.monotonic() >= desks.deadline:
        return PointerResult(queue, name, False, "pass wait budget spent; still owed")
    found = desks.resolve(name, herdr)
    if found is None:
        return PointerResult(queue, name, False, f"no Herdr agent matched {name!r}")
    agent, recent = found[0], _read(herdr, name, _RECENT).stdout
    # The screen is read last, so nothing runs between this check and the send.
    screen = _read(herdr, name)
    if prior and screens.new_audience(prior, batch[0], agent):
        prior = replace(prior, sends=0)
    if prior and prior.sends >= screens.SEND_LIMIT:
        hold = f"gave up after {prior.sends} sends without a turn"
        return PointerResult(queue, name, False, hold)
    draft = screen.returncode != 0 or draft_in_composer(screen.stdout)
    if hold := survey_hold(name, screen.stdout, draft=draft):
        return PointerResult(queue, name, False, hold)
    text = pointer_text(queue, batch[1])
    pane = (agent, recent)
    typing = screens.typing_before(batch[0], text, pane, prior=prior, now=time.time())
    # A kill before the prompt returns must not use up a send.
    screens.save_typing(state, replace(typing, sends=typing.sends - 1))
    if error := desks.prompt(herdr, name, text):
        screens.save_typing(state, prior)
        return PointerResult(queue, name, False, error)
    screens.save_typing(state, typing)
    if _wait(desks, typing, name, herdr):
        return _sent(desks, queue, name, batch[0])
    _ = desks.forget(queue, batch[0])
    hold = f"typed into {name} but no turn started; still owed"
    return PointerResult(queue, name, False, hold)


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
    prior = screens.load_typing(mark.with_suffix(".typing"))
    if prior and screens.text_taken(prior, agent, _read(target_herdr, name, _RECENT)):
        return _sent(desks, queue, name, tuple(prior.ids.split()))
    ready = agent.get("interactive_ready") is True
    focus_state = ready_focus_state(mark, ready=ready)
    hold = idle_hold(name, agent, target_herdr, focus_state=focus_state)
    if not hold and not ready:
        hold = f"{name} is not interactive-ready; held until it is"
    if hold:
        return PointerResult(queue, name, False, hold)
    return _send(desks, queue, name, herdr=target_herdr, prior=prior)


def flush[R: HerdrRun](desks: Desks[R], only: str = "") -> list[PointerResult]:
    results: list[PointerResult] = []
    for queue, desk in desks.owed().items():
        if only and queue != only:
            continue
        mark = desks.mark(queue)
        release(mark, queue, desks.forget)
        if (
            desks.unread(queue)[0]
            and (result := _type_pointer(desks, queue, desk or queue)) is not None
        ):
            results.append(result)
        else:
            mark.unlink(missing_ok=True)
            mark.with_suffix(".focus-idle").unlink(missing_ok=True)
            mark.with_suffix(".typing").unlink(missing_ok=True)
    return results


def summary(result: PointerResult) -> str:
    return (
        result.detail
        if result.typed
        else f"inbox pointer held for {result.agent}: {result.detail}"
    )
