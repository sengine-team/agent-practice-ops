"""Regression tests for the initial dispatch into a fresh Grok pane."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import grok_prompt, herdr_prompt, herdr_verify
from agent_ops.commands import CommandResult
from agent_ops.herdr_launch import LaunchOptions

if TYPE_CHECKING:
    from collections.abc import Sequence


@pytest.mark.parametrize(
    "delivery", ["submitted", "stuck", "dropped", "retry", "unreadable", "never ready"]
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
        assert args[-2:] == ["--source", "visible"]
        reads += 1
        screen = ready
        if reads < 3 or delivery == "never ready":
            screen = "Starting Grok…"
        elif delivery == "unreadable" and ["agent", "prompt", "worker", text] in calls:
            return CommandResult(1, "", "read failed")
        elif (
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
        return CommandResult(0, screen, "")

    launched = herdr_verify.start_agent_verified(
        runner, LaunchOptions("worker", "grok", "p1")
    )
    assert launched.ready == (delivery != "never ready")
    if launched.ready:
        assert reads == 3
        error = herdr_prompt.prompt_dispatch(runner, "worker", text, "grok")
        assert bool(error) == (delivery in {"dropped", "unreadable"})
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
