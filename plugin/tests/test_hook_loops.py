"""Tests for hook loop detection, polling rules, wrap-up commits, and system turns."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from _hook_helpers import (
    HOUR,
    MINUTE,
    T,
    bash,
    denied,
    edit,
    isolate_hook_state,
    new_run,
    post_bash,
    pre,
    send,
    session_of,
)
from agent_ops.runs import load_run, load_session

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return isolate_hook_state(tmp_path, monkeypatch)


@pytest.fixture
def cwd(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


# ------------------------------------------------------------------------ I2


def test_adopted_loop_alternating_check_and_wakeup_never_pauses(cwd: Path) -> None:
    """A /loop that checks, then schedules its next wake, for 3 hours."""
    for n in range(10):
        now = T + n * 20 * MINUTE
        if n:
            _ = send("UserPromptSubmit", "L", cwd, now, prompt="/loop check the PR")
        assert bash("L", cwd, now + 1, "gh pr checks 12", "pending") == ""
        assert pre("L", cwd, now + 3, "ScheduleWakeup", {"delaySeconds": 1200}) == ""
        _ = send(
            "PostToolUse",
            "L",
            cwd,
            now + 4,
            tool_name="ScheduleWakeup",
            tool_input={"delaySeconds": 1200},
            tool_response={"ok": True},
        )
        _ = send("Stop", "L", cwd, now + 5)
    run_id, reason = session_of("L")
    assert reason is None
    assert run_id is not None
    saved = load_run(run_id)
    assert saved is not None
    assert (saved.source, saved.status) == ("loop", "running")


def test_polling_with_changing_output_does_not_pause(cwd: Path) -> None:
    for n in range(8):
        reply = bash("P", cwd, T + n * 60, "gh pr checks 12", f"pending {n}")
        assert reply == ""
    assert session_of("P")[1] is None


def test_same_call_with_same_output_four_times_pauses(cwd: Path) -> None:
    for n in range(4):
        assert bash("P", cwd, T + n * 60, "gh pr checks 12", "pending") == ""
    assert session_of("P")[1] == "The same call ran 4 times in a row."
    assert denied(bash("P", cwd, T + 300, "gh pr checks 12", "pending"))


def test_parallel_subagents_running_one_diff_do_not_pause(cwd: Path) -> None:
    for n in range(4):
        command = "git diff master...HEAD"
        assert pre("S", cwd, T + n, "Bash", {"command": command}) == ""
        _ = post_bash("S", cwd, T + n + 0.5, command, "same diff", agent_id=f"a{n}")
    assert session_of("S")[1] is None


# ------------------------------------------------------------------------ I3


@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        ("git add a.py b.py", True),
        ("git add -A", True),
        ("git commit -m 'last work'", True),
        ('git commit -am "wip: finish"', True),
        ("git commit -m x && git push", False),
        ("git add . ; rm -rf x", False),
        ("git push", False),
        ("git commit -m $(rm x)", False),
        ("make build", False),
    ],
)
def test_wrapping_up_may_still_commit(cwd: Path, command: str, allowed: bool) -> None:
    run = new_run("1h job")
    env = {"AGENT_RUNS_RUN_ID": run.id}
    assert pre("W", cwd, T + 10, "Bash", {"command": "ls"}, environ=env) == ""
    reply = pre("W", cwd, T + HOUR + 5, "Bash", {"command": command}, environ=env)
    saved = load_run(run.id)
    assert saved is not None
    assert saved.status == "wrapping-up"
    assert (reply == "") is allowed
    assert denied(edit("W", cwd, T + HOUR + 6, environ=env))


# ------------------------------------------------------------------------ I4


def test_system_started_turns_do_not_count_as_turns_without_tools(cwd: Path) -> None:
    run = new_run()
    env = {"AGENT_RUNS_RUN_ID": run.id}
    assert pre("N", cwd, T + 1, "Bash", {"command": "ls"}, environ=env) == ""
    _ = send("Stop", "N", cwd, T + 2, environ=env)
    for n, text in enumerate(
        ["<task-notification>done</task-notification>", "<agent-message>hi"] * 3
    ):
        now = T + 10 + n * 10
        _ = send("UserPromptSubmit", "N", cwd, now, environ=env, prompt=text)
        assert send("Stop", "N", cwd, now + 1, environ=env) == ""
    state = load_session("N")
    assert state is not None
    assert state.paused_reason is None
    assert state.turns_without_tool == 0
