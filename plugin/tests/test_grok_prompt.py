"""Regression tests for the initial dispatch into a fresh Grok pane."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import grok_prompt, grok_screen, herdr_prompt
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

_COMPOSER = "╭─────────────╮\n│ \u276f           │\n╰── Grok 4.7 ─╯"


@pytest.mark.parametrize("delivery", ["wrapped", "sidebar-only", "sidebar-focused"])
def test_unified_delivery_checks_focus_and_right_history(
    monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    monkeypatch.setattr(grok_prompt.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    text = "Read /task and follow it."
    sent = False

    def runner(args: Sequence[str]) -> CommandResult:
        nonlocal sent
        if args[:2] == ["agent", "prompt"]:
            assert not sent
            sent = True
            return CommandResult(0, "{}", "")
        assert args == ["agent", "read", "worker", "--source", "visible"]
        header = "[Sidebar] master" if delivery == "sidebar-focused" else "master"
        history = (
            ["Read /task and", "follow it."]
            if sent and delivery in {"wrapped", "sidebar-focused"}
            else ["", ""]
        )
        composer_box = (
            "╭───────────────────╮\n│ \u276f Type a message… │\n╰──── Grok 4.7 ─────╯"
            if delivery == "sidebar-focused"
            else _COMPOSER
        )
        rows = [header, *history, *composer_box.splitlines(), "[unified]"]
        sidebar = ["+ New Agent", "Projects  [+]", "Sessions", "", "", "", ""]
        if sent:
            sidebar[3] = text
        return CommandResult(
            0,
            "\n".join(
                f" {label:<37} │  {row}"
                for label, row in zip(sidebar, rows, strict=True)
            ),
            "",
        )

    error = herdr_prompt.prompt_dispatch(runner, "worker", text, "grok")
    assert bool(error) == (delivery == "sidebar-only")
    assert sent


@pytest.mark.parametrize(
    "delivery", ["submitted", "stuck", "dropped", "retry", "unreadable", "unrelated"]
)
def test_grok_waits_for_composer_and_checks_submission(
    monkeypatch: pytest.MonkeyPatch, delivery: str
) -> None:
    monkeypatch.setattr(grok_prompt.time, "sleep", lambda _: None)
    ready = "╭─────────────╮\n│ \u276f           │\n╰── Grok 4.7 ─╯"
    text = "Read /task and follow it."
    reads = 0
    calls: list[list[str]] = []

    def runner(args: Sequence[str]) -> CommandResult:
        nonlocal reads
        calls.append(list(args))
        if args[:2] != ["agent", "read"]:
            return CommandResult(0, '{"interactive_ready":true}', "")
        assert args[-1] == "visible"
        reads += 1
        screen = ready
        if delivery == "unreadable" and ["agent", "prompt", "worker", text] in calls:
            return CommandResult(1, "", "read failed")
        if (
            ["agent", "prompt", "worker", text] in calls
            and delivery == "stuck"
            and ["agent", "send-keys", "worker", "enter"] not in calls
        ):
            screen = ready.replace("\u276f", "\u276f " + text)
        elif (
            calls.count(["agent", "prompt", "worker", text]) > (delivery == "retry")
            and delivery != "dropped"
        ):
            screen = f"{text}\n{ready}"
            if delivery == "unrelated":
                screen = screen.replace("\u276f", "\u276f different draft")
        return CommandResult(0, screen, "")

    error = herdr_prompt.prompt_dispatch(runner, "worker", text, "grok")
    assert bool(error) == (delivery in {"dropped", "unreadable", "unrelated"})
    assert calls.count(["agent", "prompt", "worker", text]) == (
        2 if delivery in {"dropped", "retry"} else 1
    )
    if delivery in {"dropped", "retry"}:
        attempts = [i for i, cmd in enumerate(calls) if cmd[:2] == ["agent", "prompt"]]
        between = calls[attempts[0] + 1 : attempts[1]]
        assert between == [["agent", "read", "worker", "--source", "visible"]] * 5
    assert calls.count(["agent", "send-keys", "worker", "enter"]) == (
        delivery == "stuck"
    )


def test_delivery_retries_a_transient_visible_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(grok_prompt.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    reads = 0

    def runner(args: Sequence[str]) -> CommandResult:
        nonlocal reads
        if args[:2] == ["agent", "prompt"]:
            return CommandResult(0, "{}", "")
        reads += 1
        if reads == 1:
            return CommandResult(1, "", "not ready")
        return CommandResult(0, f"Read /task.\n{_COMPOSER}", "")

    assert herdr_prompt.prompt_dispatch(runner, "worker", "Read /task.", "grok") == ""
