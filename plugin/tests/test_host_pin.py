"""Tests for configurable desk and chat host/model pins and ``host_pin_cli``."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from agent_ops import config, host_pin, host_pin_cli

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _pin_args(
    *,
    kind: str = "",
    model: str = "",
    scope: str = "all",
    show: bool = False,
    clear: bool = False,
) -> argparse.Namespace:
    return argparse.Namespace(
        kind=kind, model=model, scope=scope, show=show, clear=clear
    )


def test_host_pin_cli_configures_desks_and_chat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    cfg = tmp_path / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text("[desks]\nsleep_after_minutes = 30\n", encoding="utf-8")
    show_args = _pin_args(show=True)
    assert host_pin_cli.is_read_only(show_args)
    assert host_pin_cli.cmd_pin(show_args) == 0
    out = capsys.readouterr().out
    assert "desks: kind=agy model=gemini-4-neon-low (default)" in out
    assert "chat: kind=agy model=gemini-4-neon-low (default)" in out
    set_desks = _pin_args(kind="claude", model="claude-opus-5-5", scope="desks")
    assert not host_pin_cli.is_read_only(set_desks)
    assert host_pin_cli.cmd_pin(set_desks) == 0
    _ = capsys.readouterr()
    assert config.load_config(cfg).desk_sleep_minutes == 30
    assert host_pin.effective_pin("desks", cfg) == ("claude", "claude-opus-5-5")
    assert host_pin.chat_host() == ("agy", "gemini-4-neon-low")
    assert host_pin_cli.cmd_pin(_pin_args(kind="grok", scope="chat")) == 0
    _ = capsys.readouterr()
    assert host_pin.chat_host() == ("grok", None)
    assert host_pin.chat_host("agy") == ("agy", "gemini-4-neon-low")
    assert host_pin_cli.cmd_pin(_pin_args(clear=True, scope="all")) == 0
    out = capsys.readouterr().out
    assert "desks: kind=agy model=gemini-4-neon-low (default)" in out
    assert "chat: kind=agy model=gemini-4-neon-low (default)" in out
    assert config.load_config(cfg).desk_sleep_minutes == 30


def test_chat_host_defaults_and_honors_explicit_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert host_pin.chat_host() == ("agy", "gemini-4-neon-low")
    assert host_pin.chat_host(explicit_model="gemini-4-neon-high") == (
        "agy",
        "gemini-4-neon-high",
    )
    assert host_pin.chat_host(explicit_kind="grok") == ("grok", None)
    assert host_pin.chat_host("grok", "grok-4.7-fast") == ("grok", "grok-4.7-fast")
