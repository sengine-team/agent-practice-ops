"""Tests for initial worker prompt verification in ``herdr_prompt``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import herdr_prompt
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


def _agy_screen(*, history: str = "", composer: str = "") -> str:
    return f"{history}\n──────────\n> {composer}\n──────────\n"


def test_agy_prompt_dispatch_verifies_submitted_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _s: None)
    text = "Read /tmp/brief.md and follow it."
    screens = [_agy_screen(), _agy_screen(history=f"> {text}")]
    calls: list[list[str]] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        calls.append(cmd)
        if cmd[:2] == ["agent", "read"]:
            return CommandResult(0, screens.pop(0) if screens else _agy_screen(), "")
        return CommandResult(0, "{}", "")

    assert herdr_prompt.prompt_dispatch(herdr, "worker", text, "agy") == ""
    assert ["agent", "prompt", "worker", text] in calls


def test_agy_prompt_dispatch_retries_pending_with_enter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _s: None)
    text = "Read /tmp/brief.md and follow it."
    sent_enter = False
    calls: list[list[str]] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        nonlocal sent_enter
        cmd = list(args)
        calls.append(cmd)
        if cmd[:2] == ["agent", "send-keys"] and cmd[-1] == "enter":
            sent_enter = True
            return CommandResult(0, "{}", "")
        if cmd[:2] == ["agent", "read"]:
            if not any(c[:2] == ["agent", "prompt"] for c in calls):
                return CommandResult(0, _agy_screen(), "")
            if sent_enter:
                return CommandResult(0, _agy_screen(history=f"> {text}"), "")
            return CommandResult(0, _agy_screen(composer=text), "")
        return CommandResult(0, "{}", "")

    assert herdr_prompt.prompt_dispatch(herdr, "worker", text, "agy") == ""
    assert ["agent", "send-keys", "worker", "enter"] in calls


def test_agy_prompt_dispatch_retries_dropped_and_accepts_working(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(herdr_prompt.time, "sleep", lambda _s: None)
    text = "Read /tmp/brief.md and follow it."
    prompt_count = 0
    calls: list[list[str]] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        nonlocal prompt_count
        cmd = list(args)
        calls.append(cmd)
        if cmd[:2] == ["agent", "prompt"]:
            prompt_count += 1
            return CommandResult(0, "{}", "")
        if cmd[:2] == ["agent", "read"]:
            return CommandResult(0, _agy_screen(), "")
        if cmd[:2] == ["agent", "get"]:
            status = "working" if prompt_count >= 2 else "idle"
            body = json.dumps({"result": {"agent": {"agent_status": status}}})
            return CommandResult(0, body, "")
        return CommandResult(0, "{}", "")

    assert herdr_prompt.prompt_dispatch(herdr, "worker", text, "agy") == ""
    assert prompt_count == 2
