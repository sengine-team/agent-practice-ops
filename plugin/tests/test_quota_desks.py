"""Test standing desk host rotation and startup fallback."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    quota_desks,
    quota_select,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import pytest


_CODEX_SOL_MED = ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium")
_CLAUDE_SONNET_LOW = ("--model", "claude-sonnet-5-5", "--effort", "low")


def test_standing_pool_rotates_across_six_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def quota(args: Sequence[str]) -> CommandResult:
        profiles = Path(args[args.index("--profiles") + 1])
        config = tomllib.loads(profiles.read_text())
        allowed = set(config["tasks"]["oversee"]["agents"]) - {
            args[i + 1] for i, flag in enumerate(args) if flag == "--exclude"
        }
        assert "grok" not in allowed
        (kind,) = allowed
        strength = args[args.index("--strength") + 1]
        effort = args[args.index("--effort") + 1]
        return CommandResult(
            0,
            json.dumps(
                {
                    "kind": kind,
                    "model": config["strength"][strength][kind],
                    "effort": config["effort"][effort].get(kind),
                }
            ),
            "",
        )

    monkeypatch.setattr(quota_desks, "make_runner", lambda *_a: quota)
    picks = [quota_select.pick_oversee("route", slot=i) for i in range(7)]
    assert picks == [
        ("agy", ("--model", "gemini-4-hydrogen-medium")),
        ("claude", ("--model", "claude-sonnet-5-5", "--effort", "medium")),
        ("codex", ("-m", "gpt-6.1-terra", "-c", "model_reasoning_effort=medium")),
        ("agy", ("--model", "gemini-4-neon-low")),
        ("claude", _CLAUDE_SONNET_LOW),
        ("codex", (*_CODEX_SOL_MED[:-1], "model_reasoning_effort=low")),
        picks[0],
    ]


def _profile_quota(
    exhausted: set[str], calls: list[list[str]]
) -> Callable[[Sequence[str]], CommandResult]:
    def quota(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        config = tomllib.loads(Path(args[args.index("--profiles") + 1]).read_text())
        excluded = {args[i + 1] for i, flag in enumerate(args) if flag == "--exclude"}
        allowed = [
            k
            for k in config["tasks"]["oversee"]["agents"]
            if k not in excluded and k not in exhausted
        ]
        if not allowed:
            return CommandResult(1, '{"kind": null}', "")
        kind = allowed[0]
        strength = args[args.index("--strength") + 1]
        effort = args[args.index("--effort") + 1]
        return CommandResult(
            0,
            json.dumps(
                {
                    "kind": kind,
                    "model": config["strength"][strength][kind],
                    "effort": config["effort"][effort].get(kind),
                }
            ),
            "",
        )

    return quota


def test_general_staff_autoselects_balanced_low_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: _profile_quota(set(), calls)
    )
    picks = {quota_select.pick_oversee("oversee", slot=i) for i in range(9)}
    assert picks == {("agy", ("--model", "gemini-4-neon-low"))}
    assert all(c[c.index("--strength") + 1] == "balanced" for c in calls)
    assert all(c[c.index("--effort") + 1] == "low" for c in calls)
    assert all("claude" not in c and "codex" not in c for c in calls)


def test_general_staff_falls_back_when_agy_quota_is_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: _profile_quota({"agy"}, calls)
    )
    assert quota_select.pick_oversee("oversee", slot=3) == (
        "claude",
        _CLAUDE_SONNET_LOW,
    )
    assert quota_select.pick_desk_fallback("oversee") == ("claude", _CLAUDE_SONNET_LOW)


def test_general_staff_explicit_kind_overrides_neon_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: _profile_quota(set(), calls)
    )
    assert quota_select.pick_oversee("oversee", "codex")[0] == "codex"
    monkeypatch.setattr(quota_desks.host_pin, "desk_pin", lambda: ("claude", None))
    assert quota_select.pick_oversee("oversee")[0] == "claude"
    assert calls
    assert all(call[:1] == ["status"] for call in calls)


def test_general_staff_codex_startup_fallback_prefers_neon_low(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: _profile_quota(set(), calls)
    )
    assert quota_select.pick_desk_fallback("oversee") == (
        "agy",
        ("--model", "gemini-4-neon-low"),
    )


def test_standing_pool_uses_available_quota_and_rejects_grok_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = iter(
        [
            CommandResult(0, '{"kind":"grok","model":"grok-4.7"}', ""),
            CommandResult(
                0, '{"kind":"claude","model":"claude-sonnet-5-5","effort":"medium"}', ""
            ),
        ]
    )
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: lambda _argv: next(replies)
    )
    assert quota_select.pick_oversee("route") == (
        "claude",
        ("--model", "claude-sonnet-5-5", "--effort", "medium"),
    )
