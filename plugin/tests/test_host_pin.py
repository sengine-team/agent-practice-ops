"""Tests for configurable desk and chat host/model pins and ``agent-ops desks pin``."""

from __future__ import annotations

import argparse
import json
import time
from typing import TYPE_CHECKING

from agent_ops import chat_cli, cli, config, host_pin, quota_detect, quota_select
from agent_ops.cli_parallel import perm_spec
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest
    from agent_ops.commands import Runner


def _ok(payload: dict[str, object]) -> CommandResult:
    return CommandResult(0, json.dumps({"result": payload}), "")


def _stub(calls: list[list[str]]) -> Runner:
    replies: dict[tuple[str, ...], CommandResult] = {
        ("workspace", "list"): _ok({"workspaces": []}),
        ("workspace", "create"): _ok(
            {"root_pane": {"workspace_id": "wC", "pane_id": "wC:p1"}}
        ),
        ("tab", "create"): _ok(
            {"root_pane": {"workspace_id": "wC", "pane_id": "wC:p2"}}
        ),
        ("agent", "list"): _ok({"agents": []}),
        ("agent", "read"): CommandResult(0, "───\n> \n───\n", ""),
        ("agent", "get"): _ok({"agent": {"agent_status": "working"}}),
    }

    def run(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        hit = (r for p, r in replies.items() if tuple(args[: len(p)]) == p)
        return next(hit, CommandResult(0, "{}", ""))

    return run


def test_desks_pin_cli_configures_desks_and_chat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg = tmp_path / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text("[desks]\nsleep_after_minutes = 30\n", encoding="utf-8")
    assert cli.main(["desks", "pin", "--show"]) == 0
    out = capsys.readouterr().out
    assert "desks: quota-aware model rotation" in out
    assert "chat: kind=agy model=gemini-4-neon-low (default)" in out
    args = [
        "desks",
        "pin",
        "--kind",
        "claude",
        "--model",
        "claude-opus-5-5",
        "--scope",
        "desks",
    ]
    assert cli.main(args) == 0
    _ = capsys.readouterr()
    assert config.load_config(cfg).desk_sleep_minutes == 30
    assert quota_detect.oversee_host("oversee") == (
        "claude",
        ("--model", "claude-opus-5-5"),
    )
    assert quota_detect.oversee_host("oversee", "grok")[0] == "grok"
    assert host_pin.chat_host() == ("agy", "gemini-4-neon-low")
    assert cli.main(["desks", "pin", "--kind", "grok", "--scope", "chat"]) == 0
    _ = capsys.readouterr()
    assert host_pin.chat_host() == ("grok", None)
    assert cli.main(["desks", "pin", "--kind", "grok"]) == 1
    assert host_pin.chat_host() == ("grok", None)
    assert host_pin.chat_host("agy") == ("agy", "gemini-4-neon-low")
    assert cli.main(["desks", "pin", "--clear", "--scope", "all"]) == 0
    out = capsys.readouterr().out
    assert "desks: quota-aware model rotation" in out
    assert "chat: kind=agy model=gemini-4-neon-low (default)" in out
    assert config.load_config(cfg).desk_sleep_minutes == 30


def test_chat_pins_to_agy_neon_low_and_honors_explicit_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path / "st" / "agent-ops"))
    asked: list[object] = []

    def fail_quota(*args: object, **kwargs: object) -> tuple[str, tuple[str, ...]]:
        asked.append((args, kwargs))
        return ("grok", ("--model", "grok-4.7"))

    monkeypatch.setattr(quota_select, "pick_via_quota", fail_quota)
    cases: tuple[tuple[list[str], tuple[str, str]], ...] = (
        (["default-topic", "--no-focus"], ("agy", "gemini-4-neon-low")),
        (
            ["model-only", "--model", "gemini-4-neon-high", "--no-focus"],
            ("agy", "gemini-4-neon-high"),
        ),
        (["kind-only", "--kind", "grok", "--no-focus"], ("grok", "grok-4.7")),
        (
            ["both", "--kind", "grok", "--model", "grok-4.7-fast", "--no-focus"],
            ("grok", "grok-4.7-fast"),
        ),
    )
    for argv, want in cases:
        calls: list[list[str]] = []
        parser = argparse.ArgumentParser()
        chat_cli.register(parser.add_subparsers(dest="command"))
        parsed = parser.parse_args(["chat", *argv])
        assert chat_cli.cmd_args(parsed, perm_spec, _stub(calls)) == 0
        start = next(c for c in calls if c[:2] == ["agent", "start"])
        got = (start[start.index("--kind") + 1], start[start.index("--model") + 1])
        assert got == want
    assert asked == []
