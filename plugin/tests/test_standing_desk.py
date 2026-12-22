"""Tests for clearing inherited leader state in a standing Herdr workspace."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, standing_desk
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable


def _leader_environment() -> dict[str, str]:
    return {
        "HERDR_ENV": "1",
        "HERDR_WORKSPACE_ID": "w-oversee",
        "CLAUDE_CODE_SESSION_ID": "leader",
        "CODEX_THREAD_ID": "thread",
        "AGENT_RUNS_RUN_ID": "r-inherited",
    }


@pytest.mark.parametrize("label", ["ap:ovr", "oversee", "oversee-runs", "ovr:ap"])
def test_leader_workspace_temporarily_releases_inherited_bindings(
    monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    monkeypatch.setattr(
        standing_desk, "_lookup_workspace_label", lambda _workspace: label
    )
    environ = _leader_environment()

    with standing_desk.detached_bindings(environ):
        assert environ == {"HERDR_ENV": "1", "HERDR_WORKSPACE_ID": "w-oversee"}
    assert environ == _leader_environment()


@pytest.mark.parametrize(
    "worker_environment",
    [
        {"AGENT_OPS_DISPATCH_ID": "d-1"},
        {"AGENT_OPS_INTERACTIVE": "1"},
        {"AGENT_RUNS_UNIT": "unit-1"},
    ],
)
def test_worker_keeps_bindings_without_a_workspace_lookup(
    monkeypatch: pytest.MonkeyPatch, worker_environment: dict[str, str]
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(
        standing_desk,
        "_lookup_workspace_label",
        lambda workspace: seen.append(workspace),
    )
    environ = {**_leader_environment(), **worker_environment}

    with standing_desk.detached_bindings(environ):
        assert environ["CLAUDE_CODE_SESSION_ID"] == "leader"
        assert environ["AGENT_RUNS_RUN_ID"] == "r-inherited"
    assert seen == []


@pytest.mark.parametrize("label", ["ap:ao", "ao", None])
def test_non_leader_workspace_keeps_bindings(
    monkeypatch: pytest.MonkeyPatch, label: object
) -> None:
    monkeypatch.setattr(
        standing_desk, "_lookup_workspace_label", lambda _workspace: label
    )
    environ = _leader_environment()

    with standing_desk.detached_bindings(environ):
        assert environ["CLAUDE_CODE_SESSION_ID"] == "leader"


def test_workspace_lookup_has_a_short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_runner(
        program: str, *, seconds: float = 120.0
    ) -> Callable[[list[str]], CommandResult]:
        seen["program"] = program
        seen["seconds"] = seconds
        return lambda _args: CommandResult(1, "", "down")

    monkeypatch.setattr(standing_desk, "make_runner", fake_runner)

    assert standing_desk._lookup_workspace_label("w-oversee") is None
    assert seen == {"program": "herdr", "seconds": 1.0}


@pytest.mark.parametrize(
    ("unit", "message"),
    [("", "No run for this session"), ("unit-1", "Run r-inherited is missing")],
)
def test_cli_resolves_the_calling_run_on_a_standing_desk(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unit: str,
    message: str,
) -> None:
    env = _leader_environment()
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AGENT_RUNS_UNIT", unit)
    monkeypatch.setattr(standing_desk, "_lookup_workspace_label", lambda _: "ap:ovr")
    assert cli.main(["mode", "build"]) == 1
    assert message in capsys.readouterr().err
    assert all(os.environ[key] == value for key, value in env.items())
    assert os.environ["AGENT_RUNS_UNIT"] == unit


def test_integrator_reset_keeps_the_agent_binding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in _leader_environment().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        standing_desk,
        "_lookup_workspace_label",
        lambda _workspace: pytest.fail("integrator reset must not detach the caller"),
    )

    assert cli.main(["integrator", "reset", "r-20261211-1943-f6f4"]) == 1
    _out, err = capsys.readouterr()
    assert "CLAUDE_CODE_SESSION_ID" in err
    assert os.environ["CLAUDE_CODE_SESSION_ID"] == "leader"
