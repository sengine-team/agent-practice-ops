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
    ready_focus_state,
    survey_hold,
    urgent_hold,
)
from agent_ops.message_focus_idle import (
    idle_hold as idle_hold,
)
from agent_ops.message_screen import claude_queued as claude_queued
from agent_ops.message_screen import composer_known as composer_known
from agent_ops.message_screen import draft_in_composer as draft_in_composer
from agent_ops.message_screen import force_observed as force_observed
from agent_ops.message_screen import history_count as history_count

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


class Output(Protocol):
    @property
    def returncode(self) -> int: ...
    @property
    def stdout(self) -> str: ...


type HerdrRun = Callable[[list[str]], Output]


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
    urgent: bool = False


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


def typed_nothing(error: str) -> bool:
    """Only a herdr that never ran proves it; a timeout may have typed the text."""
    return error.startswith("herdr agent prompt failed (127)")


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


def _wait[R: HerdrRun](desks: Desks[R], typing: screens.Typing, name: str) -> bool:
    deadline = time.monotonic() + screens.WAIT_SECONDS
    while True:
        herdr = desks.herdr
        found = desks.resolve(name, herdr)
        agent = found[0] if found else None
        screen = _read(herdr, name)
        recent = screen if typing.background_working else _read(herdr, name, _RECENT)
        if screens.turn_started(typing, agent, screen, recent):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(screens.POLL_SECONDS)


def _prepare[R: HerdrRun](
    desks: Desks[R],
    name: str,
    *,
    prior: screens.Typing | None,
    batch: UnreadBatch,
) -> str | screens.Typing:
    """Return why not to send now, or the pane as it is just before the send."""
    if time.monotonic() >= desks.deadline:
        return "pass wait budget spent; still owed"
    herdr = desks.herdr
    found = desks.resolve(name, herdr)
    if found is None:
        return f"no Herdr agent matched {name!r}"
    agent = found[0]
    # Herdr can only scroll an alternate screen when the agent is idle.
    source = (("visible",), _RECENT)[agent.get("background_working") is not True]
    recent = _read(herdr, name, source)
    if recent.returncode != 0:
        # Without a baseline, an older copy of the text could pass as proof.
        return f"{name} recent output could not be read; held"
    # The screen is read last, so nothing runs between this check and the send.
    screen = _read(herdr, name)
    if prior and screens.new_audience(prior, batch[0], agent):
        prior = replace(prior, sends=0)
    if prior and prior.sends >= screens.SEND_LIMIT:
        return f"gave up after {prior.sends} sends without a turn"
    draft = any((screen.returncode != 0, draft_in_composer(screen.stdout)))
    if hold := survey_hold(name, screen.stdout, draft=draft):
        return hold
    pane = (agent, recent.stdout)
    return screens.typing_before(batch[0], batch[1], pane, prior=prior, now=time.time())


def _deliver[R: HerdrRun](
    desks: Desks[R],
    queue: str,
    name: str,
    *,
    prior: screens.Typing | None,
    typing: screens.Typing,
) -> str:
    """Type the pointer and wait for its turn; return why it is still owed."""
    state = desks.mark(queue).with_suffix(".typing")
    # A kill before the prompt returns must not use up a send.
    screens.save_typing(state, replace(typing, sends=typing.sends - 1))
    if error := desks.prompt(desks.herdr, name, typing.text):
        screens.save_typing(state, prior if typed_nothing(error) else typing)
        return error
    screens.save_typing(state, typing)
    if _wait(desks, typing, name):
        return ""
    _ = desks.forget(queue, tuple(typing.ids.split()))
    return f"typed into {name} but no turn started; still owed"


def _send[R: HerdrRun](
    desks: Desks[R], queue: str, name: str, prior: screens.Typing | None
) -> PointerResult | None:
    batch = desks.unread(queue)
    if not batch[0]:
        return None
    pointer = (batch[0], pointer_text(queue, batch[1]))
    typing = _prepare(desks, name, prior=prior, batch=pointer)
    hold = (
        typing
        if isinstance(typing, str)
        else _deliver(desks, queue, name, prior=prior, typing=typing)
    )
    if hold:
        return PointerResult(queue, name, False, hold)
    return _sent(desks, queue, name, batch[0])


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
    if prior:
        source = ("visible",) if prior.background_working else _RECENT
        history = _read(target_herdr, name, source)
        if all((history.returncode == 0, screens.text_taken(prior, agent, history))):
            return _sent(desks, queue, name, tuple(prior.ids.split()))
    ready = agent.get("interactive_ready") is True
    focus_state = ready_focus_state(mark, ready=ready)
    hold = (
        urgent_hold(name, agent, target_herdr, focus_state=focus_state)
        if desks.urgent
        else idle_hold(name, agent, target_herdr, focus_state=focus_state)
    )
    if not any((hold, ready, desks.urgent)):
        hold = f"{name} is not interactive-ready; held until it is"
    if hold:
        return PointerResult(queue, name, False, hold)
    return _send(replace(desks, herdr=target_herdr), queue, name, prior)


def flush[R: HerdrRun](desks: Desks[R], only: str = "") -> list[PointerResult]:
    results: list[PointerResult] = []
    for queue, desk in desks.owed().items():
        if only not in ("", queue):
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
