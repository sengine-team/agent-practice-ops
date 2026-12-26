"""Regression tests for Grok's visible startup screen."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import grok_screen, grok_startup, herdr_verify
from agent_ops.commands import CommandResult, make_runner
from agent_ops.herdr_launch import LaunchOptions
from agent_ops.herdr_trust import is_folder_trust_prompt

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

NATIVE_OPTIONS = "▶ y Yes, proceed\nn No, quit\nEnter or y to trust · n or Esc to quit"
GROK_TRUST = "Do you trust the contents of this directory?\nYes, proceed y\n"
COMPOSER = "╭─────────────╮\n│ \u276f           │\n╰── Grok 4.7 ─╯"
HOOK_LOAD_BANNER = "Hooks loaded with 1 error. See /hooks or grok inspect."


def _unified(screen: str, *, focused: bool = False) -> str:
    header = "[Sidebar] master /work/project" if focused else "master /work/project"
    rows = [header, "", "", "", *screen.splitlines()]
    labels = {0: "▏+ New Agent", 2: "Projects   [+]", 4: "Sessions"}
    return "\n".join(
        f" {labels.get(index, ''):<37} │  {row}" for index, row in enumerate(rows)
    )


@pytest.mark.parametrize("banner", ["", f"{HOOK_LOAD_BANNER}\n"])
def test_unified_startup_moves_focus_from_sidebar_to_composer(
    monkeypatch: pytest.MonkeyPatch, banner: str
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    body = f"{banner}{COMPOSER}\n[unified]"
    ready = _unified(body)
    screens = iter([_unified(body, focused=True), ready])
    keys: list[list[str]] = []

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "send-keys"]:
            keys.append(list(args[3:]))
            return CommandResult(0, "{}", "")
        assert args == ["agent", "read", "worker", "--source", "visible"]
        return CommandResult(0, next(screens), "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        ready,
        False,
    )
    assert keys == [["esc"]]


def test_unified_startup_falls_back_to_tab_and_bounds_sidebar_focus_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    body = f"{COMPOSER}\n[unified]"
    focused = _unified(body, focused=True)
    ready = _unified(body)
    screens = iter([focused, focused, ready])
    keys: list[list[str]] = []

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "send-keys"]:
            keys.append(list(args[3:]))
            return CommandResult(0, "{}", "")
        return CommandResult(0, next(screens), "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        ready,
        False,
    )
    assert keys == [["esc"], ["tab"]]


def test_unified_startup_unfocuses_sidebar_before_approving_trust(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    ready = _unified(f"{COMPOSER}\n[unified]")
    screens = iter([_unified(GROK_TRUST, focused=True), _unified(GROK_TRUST), ready])
    keys: list[list[str]] = []

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "send-keys"]:
            keys.append(list(args[3:]))
            return CommandResult(0, "{}", "")
        return CommandResult(0, next(screens), "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        ready,
        True,
    )
    assert keys == [["esc"], ["y", "enter"]]


@pytest.mark.parametrize("missing", ["+ New Agent", "Projects", "Sessions", "│"])
def test_partial_sidebar_is_not_cropped(missing: str) -> None:
    screen = _unified(COMPOSER).replace(missing, "", 1)
    assert grok_screen.right_viewport(screen) == (screen, False)
    assert grok_screen.composer(screen) is None


@pytest.mark.parametrize(
    ("body", "focused", "expected_keys"),
    [
        (GROK_TRUST, False, ["y", "enter"]),
        (GROK_TRUST, True, ["esc"]),
        (f"{HOOK_LOAD_BANNER}\nHooks need review\n{GROK_TRUST}", False, []),
        (f"{HOOK_LOAD_BANNER}\nHooks need review\n{GROK_TRUST}", True, []),
    ],
)
def test_unified_startup_checks_active_dialog(
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    focused: bool,
    expected_keys: list[str],
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    screen = _unified(body, focused=focused)
    keys: list[str] = []

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "send-keys"]:
            keys.extend(args[3:])
            return CommandResult(1, "", "input failed")
        return CommandResult(0, screen, "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        "",
        False,
    )
    assert keys == expected_keys


@pytest.mark.parametrize("start_code", ["", "agent_not_ready", "agent_wait_timeout"])
def test_verified_start_approves_a_visible_directory_trust_prompt(
    monkeypatch: pytest.MonkeyPatch, start_code: str
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    trust = (
        GROK_TRUST.replace("Yes, proceed y", NATIVE_OPTIONS)
        if start_code
        else GROK_TRUST
    )
    screens = iter(["Starting Grok...", trust, trust, COMPOSER])
    calls: list[list[str]] = []

    def runner(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        if args[:2] == ["agent", "start"] and start_code:
            return CommandResult(1, json.dumps({"error": {"code": start_code}}), "")
        if args[:2] == ["agent", "read"]:
            assert args[-1] == "visible"
            return CommandResult(0, next(screens), "")
        return CommandResult(0, "{}", "")

    launched = herdr_verify.start_agent_verified(
        runner, LaunchOptions("worker", "grok", "p1")
    )
    assert (launched.ready, launched.trust_approved) == (True, True)
    assert [call for call in calls if call[1] == "send-keys"] == [
        ["agent", "send-keys", "worker", "y", "enter"]
    ]


def test_unreadable_visible_screen_stays_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "read"]:
            assert args[-1] == "visible"
            return CommandResult(1, "", "unreadable")
        return CommandResult(0, "{}", "")

    launched = herdr_verify.start_agent_verified(
        runner, LaunchOptions("worker", "grok", "p1")
    )
    assert (launched.ready, launched.waiting_on_prompt) == (False, True)


@pytest.mark.parametrize(
    "screen",
    [
        f"{HOOK_LOAD_BANNER}\n{COMPOSER}",
        f"{COMPOSER}\n  Hooks loaded with 2 errors. See /hooks or grok inspect.  ",
    ],
)
def test_hook_load_banner_allows_composer_wait(
    monkeypatch: pytest.MonkeyPatch, screen: str
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    screens = iter([HOOK_LOAD_BANNER, screen])

    def runner(args: Sequence[str]) -> CommandResult:
        assert args == ["agent", "read", "worker", "--source", "visible"]
        return CommandResult(0, next(screens), "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        screen,
        False,
    )


def test_visible_hook_review_stops_composer_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)
    screens = iter([f"{HOOK_LOAD_BANNER}\nHooks need review\n", COMPOSER])

    def runner(args: Sequence[str]) -> CommandResult:
        assert args == ["agent", "read", "worker", "--source", "visible"]
        return CommandResult(0, next(screens), "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        "",
        False,
    )


@pytest.mark.parametrize(
    "screen",
    [
        f"{GROK_TRUST}╭─────────────╮\n│ \u276f draft │\n╰── Grok 4.7 ─╯",
        f"{COMPOSER}\n{HOOK_LOAD_BANNER}\nHooks need review",
    ],
)
def test_composer_with_prompt_text_is_not_approved(
    monkeypatch: pytest.MonkeyPatch,
    screen: str,
) -> None:
    monkeypatch.setattr(grok_screen.time, "sleep", lambda _seconds: None)

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "send-keys"]:
            pytest.fail(f"unexpected keys sent: {args}")
        return CommandResult(0, screen, "")

    assert grok_startup.await_composer(runner, "worker", approve_trust=True) == (
        "",
        False,
    )


@pytest.mark.parametrize("approve", [True, False])
def test_failed_or_disabled_approval_keeps_dispatch_waiting(approve: bool) -> None:
    keys: list[list[str]] = []

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:2] == ["agent", "send-keys"]:
            keys.append(list(args[3:]))
            return CommandResult(1, "", "input failed")
        return CommandResult(0, GROK_TRUST, "")

    launched = herdr_verify.start_agent_verified(
        runner, LaunchOptions("worker", "grok", "p1", approve_trust=approve)
    )
    assert launched.waiting_on_prompt
    assert not launched.trust_approved
    assert keys == ([["y", "enter"]] if approve else [])


def test_stalled_read_uses_remaining_poll_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = tmp_path / "herdr"
    reader.write_text("#!/bin/sh\nexec sleep 5\n")
    reader.chmod(0o755)
    monkeypatch.setattr(grok_screen, "_VISIBLE_SCREEN_TIMEOUT_SECONDS", 0.1)
    start = time.monotonic()
    assert not list(grok_screen.visible_screens(make_runner(str(reader)), "worker"))
    assert time.monotonic() - start < 2


@pytest.mark.parametrize(
    "screen",
    [
        GROK_TRUST.replace("Yes, proceed y", "> 1. Yes, continue"),
        GROK_TRUST.replace("proceed y", "proceed yesterday"),
        GROK_TRUST.splitlines()[0],
        "Never trust this folder automatically.",
        "Trust this folder to continue\nRunning tests...",
        f"{GROK_TRUST}Starting build...",
        f"{GROK_TRUST}Hooks need review",
    ],
)
def test_partial_or_obsolete_text_cannot_confirm_directory_trust(screen: str) -> None:
    assert not is_folder_trust_prompt(screen, "grok")
