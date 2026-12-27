"""Turn evidence for a typed pointer, and the state saved until it is confirmed."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import message_screen
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from pathlib import Path

EMPTY, TEXT = "\u276f \n", "Agent Ops: check the mount."
BEFORE = {"agent_status": "idle", "state_change_seq": 4, "completion_seq": 7}


def _typing() -> message_screen.Typing:
    return message_screen.typing_before(
        ("h-1",), TEXT, (BEFORE, EMPTY), prior=None, now=10.0
    )


@pytest.mark.parametrize(
    ("change", "screen", "started"),
    [
        ({}, EMPTY, False),
        ({"agent_status": "working"}, EMPTY, True),
        ({"agent_status": "working"}, f"\u276f {TEXT}\n", False),
        ({"completion_seq": 8}, EMPTY, True),
        ({"state_change_seq": 5}, EMPTY, True),
        ({"state_change_seq": 5}, "\u276f half typed\n", False),
        ({}, "\u276f Agent Ops: check\n  the mount.\n\u276f \n", True),
    ],
)
def test_turn_evidence(change: dict[str, object], screen: str, started: bool) -> None:
    result = CommandResult(0, screen)
    agent = BEFORE | change
    assert message_screen.turn_started(_typing(), agent, result, result) is started


def test_saved_typing_survives_a_round_trip_and_counts_sends(tmp_path: Path) -> None:
    path = tmp_path / "sys.typing"
    message_screen.save_typing(path, _typing())
    assert message_screen.load_typing(path) == _typing()
    pane = (BEFORE, EMPTY)
    again = message_screen.typing_before(
        ("h-1",), TEXT, pane, prior=_typing(), now=99.0
    )
    assert again == replace(_typing(), sends=2)
    message_screen.save_typing(path, None)
    assert message_screen.load_typing(path) is None


@pytest.mark.parametrize("content", ["", "{", "[]", "[1]", "{}"])
def test_unreadable_typing_state_is_ignored(tmp_path: Path, content: str) -> None:
    path = tmp_path / "sys.typing"
    _ = path.write_text(content, encoding="utf-8")
    assert message_screen.load_typing(path) is None


@pytest.mark.parametrize(("ids", "first"), [(("h-1", "h-2"), 10.0), (("h-3",), 99.0)])
def test_alert_clock_runs_on_only_for_the_same_mail(
    ids: tuple[str, ...], first: float
) -> None:
    pane = (BEFORE, EMPTY)
    again = message_screen.typing_before(ids, TEXT, pane, prior=_typing(), now=99.0)
    assert again.first == first


@pytest.mark.parametrize(
    ("before_bg", "change", "screen", "started"),
    [
        (True, {}, EMPTY, False),
        (True, {"background_working": False}, EMPTY, True),
        (True, {"completion_seq": 8}, EMPTY, True),
        (True, {"state_change_seq": 5}, EMPTY, True),
        (True, {}, "\u276f Agent Ops: check\n  the mount.\n\u276f \n", True),
        (False, {}, EMPTY, False),
        (False, {"state_change_seq": 5}, EMPTY, True),
    ],
)
def test_turn_evidence_from_working_avoids_false_positive(
    before_bg: bool,
    change: dict[str, object],
    screen: str,
    started: bool,
) -> None:
    before: dict[str, object] = {
        "agent_status": "working",
        "background_working": before_bg,
        "state_change_seq": 4,
        "completion_seq": 7,
    }
    typing = message_screen.typing_before(
        ("h-1",), TEXT, (before, EMPTY), prior=None, now=10.0
    )
    result = CommandResult(0, screen)
    assert (
        message_screen.turn_started(typing, before | change, result, result) is started
    )


def test_saved_typing_round_trips_background_working(tmp_path: Path) -> None:
    before: dict[str, object] = {
        "agent_status": "working",
        "background_working": True,
        "state_change_seq": 4,
        "completion_seq": 7,
    }
    typing = message_screen.typing_before(
        ("h-1",), TEXT, (before, EMPTY), prior=None, now=10.0
    )
    path = tmp_path / "sys.typing"
    message_screen.save_typing(path, typing)
    assert message_screen.load_typing(path) == typing
    assert typing.background_working is True
