from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import desk_screen, desk_sleep, handoffs, prompts
from agent_ops.commands import CommandResult
from test_desks import (
    EMPTY_SCREEN,
    MIN,
    PROMPT,
    FakeHerdr,
    _idle_for,
    _observe,
    _opts,
)
from test_desks import divs as divs
from test_herdr_quota_text import MENU

if TYPE_CHECKING:
    from collections.abc import Callable

    from test_desks import Divs

USAGE = "You've hit your usage limit. Try again tomorrow."
DIALOG = "Pick one\nEnter to select · Esc to cancel"
DRAFT = f"{PROMPT} half typed"
ESC = ["agent", "send-keys", "wH2:p7", "esc"]


@pytest.mark.parametrize(
    ("kind", "rc", "screen", "state"),
    [
        ("agy", 0, MENU, ("", False, "menu")),
        ("claude", 0, MENU, ("", True, "")),
        ("agy", 0, f"{MENU}\n──────\n{DRAFT}\n", ("", True, "")),
        ("codex", 0, USAGE, ("", False, "limit")),
        ("agy", 0, "Quota limit reached. Wait until reset.", ("", False, "limit")),
        ("codex", 0, f"earlier: {USAGE}\nmore work\n{PROMPT} \n", ("", False, "")),
        ("codex", 0, f"{USAGE}\n{DRAFT}", ("", True, "")),
        ("agy", 1, MENU, ("desk screen unreadable", True, "")),
        ("claude", 0, DIALOG, ("question dialog open", False, "")),
        ("claude", 0, DRAFT, ("", True, "")),
    ],
    ids=[
        "menu",
        "menu-other-host",
        "menu-above-composer",
        "usage",
        "agy-limit",
        "quoted-banner",
        "banner-with-draft",
        "unreadable",
        "question",
        "draft",
    ],
)
def test_screen_quota_and_blockers(
    kind: str, rc: int, screen: str, state: desk_screen.ScreenState
) -> None:
    def read(args: list[str]) -> CommandResult:
        assert args == ["agent", "read", "wH2:p7", "--source", "visible"]
        return CommandResult(rc, screen)

    assert desk_screen.read_screen(read, "wH2:p7", kind) == state


def _keys(herdr: FakeHerdr) -> list[list[str]]:
    return [c for c in herdr.calls if c[:2] == ["agent", "send-keys"]]


def _clear(herdr: FakeHerdr) -> None:
    herdr.screen = EMPTY_SCREEN


@pytest.mark.parametrize(
    ("kind", "screen", "keys"),
    [("agy", MENU, [ESC]), ("codex", USAGE, []), ("agy", "Quota limit reached.", [])],
)
def test_quota_desk_sleeps_with_ledger_handoff(
    divs: Divs, kind: str, screen: str, keys: list[list[str]]
) -> None:
    _idle_for(30 * MIN)
    item = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "T", "M"))
    _ = handoffs.update_handoff(item.id, lambda h: replace(h, delivered=1.0))
    herdr = FakeHerdr(kind=kind, screen=screen, on_escape=_clear)
    ap = [divs["agent-practice"]]
    assert not _observe(herdr, divs).draft
    dry = desk_sleep.sleep_desks(ap, herdr, divs, _opts(dry_run=True))
    note = prompts.handoff_path("ovr-ap")
    assert (dry, note.exists(), _keys(herdr), herdr.closed()) == (
        ["would sleep ap:ovr"],
        False,
        [],
        [],
    )
    [line] = desk_sleep.sleep_desks(ap, herdr, divs, _opts())
    assert line.startswith("slept ap:ovr")
    text = note.read_text()
    assert text.startswith("ap:ovr slept after reaching its quota")
    assert f"Open handoffs in the division ledger: {item.id}." in text
    assert "restore any session-local work" in text
    assert _keys(herdr) == keys
    assert not any(c[:2] == ["agent", "prompt"] for c in herdr.calls)
    assert herdr.closed() == ["wH2:p7"]


def test_current_note_is_reused(divs: Divs) -> None:
    _idle_for(30 * MIN)
    _ = prompts.write_prompt("handoff-ovr-ap", "Open threads: none.")
    herdr = FakeHerdr(kind="codex", screen=USAGE)
    [line] = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert line.startswith("slept ap:ovr")
    assert "Open threads: none." in prompts.handoff_path("ovr-ap").read_text()


def test_quota_arriving_during_wait_sleeps_without_model_note(divs: Divs) -> None:
    _idle_for(30 * MIN)
    herdr = FakeHerdr(kind="codex")

    def pause(_s: float) -> None:
        herdr.screen = USAGE

    lines = desk_sleep.sleep_desks(
        [divs["agent-practice"]], herdr, divs, _opts(wait_s=5.0, pause=pause)
    )
    assert lines[0] == "asked ap:ovr for a handoff note"
    assert lines[-1].startswith("slept ap:ovr")
    assert prompts.handoff_path("ovr-ap").read_text().startswith("ap:ovr slept")


def _swap_pane(herdr: FakeHerdr) -> None:
    herdr.pane, herdr.screen = "wH2:p8", EMPTY_SCREEN


def _new_work(herdr: FakeHerdr) -> None:
    herdr.screen = EMPTY_SCREEN
    _ = handoffs.add_handoff(handoffs.HandoffInput("agent-practice", "New", "Go"))


@pytest.mark.parametrize(
    ("change", "escape_rc", "reason"),
    [
        (lambda h: None, 1, "could not dismiss quota menu with Escape"),
        (lambda h: None, 0, "quota menu did not clear"),
        (lambda h: setattr(h, "read_rc", 1), 0, "desk screen unreadable"),
        (lambda h: setattr(h, "screen", DIALOG), 0, "question dialog open"),
        (lambda h: setattr(h, "screen", DRAFT), 0, "unsent typed input"),
        (_swap_pane, 0, "desk pane changed before close"),
        (_new_work, 0, "1 undelivered handoff(s)"),
    ],
    ids=["failed-esc", "menu-stays", "unreadable", "question", "draft", "pane", "work"],
)
def test_unsafe_quota_paths_keep_desk_awake(
    divs: Divs, change: Callable[[FakeHerdr], object], escape_rc: int, reason: str
) -> None:
    _idle_for(30 * MIN)
    herdr = FakeHerdr(kind="agy", screen=MENU, escape_rc=escape_rc, on_escape=change)
    [line] = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert line.startswith("kept ap:ovr awake")
    assert reason in line
    assert _keys(herdr) == [ESC]
    assert not any(c[:2] == ["agent", "prompt"] for c in herdr.calls)
    assert herdr.closed() == []
    assert not prompts.handoff_path("ovr-ap").exists()


def test_note_write_failure_keeps_desk_awake(
    divs: Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _idle_for(30 * MIN)

    def fail(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(prompts, "atomic_write", fail)
    herdr = FakeHerdr(kind="codex", screen=USAGE)
    [line] = desk_sleep.sleep_desks([divs["agent-practice"]], herdr, divs, _opts())
    assert "could not write quota handoff: disk full" in line
    assert (herdr.closed(), _keys(herdr)) == ([], [])
