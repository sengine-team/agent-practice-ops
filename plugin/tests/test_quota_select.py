"""Tests for opt-in agent-practice-quota-select integration and overseer fallback."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_batch,
    dispatch_worker,
    prompts,
    quota_select,
)
from agent_ops.commands import CommandResult
from agent_ops.tiers import TierTarget

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _fake_herdr(agents: list[dict[str, object]], calls: list[list[str]] | None = None):
    replies = {
        ("agent", "list"): json.dumps({"result": {"agents": agents}}),
        ("workspace", "list"): json.dumps({"result": {"workspaces": []}}),
        ("workspace", "create"): json.dumps(
            {"result": {"root_pane": {"workspace_id": "wQ1", "pane_id": "wQ1:p1"}}}
        ),
    }

    def run(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        if calls is not None:
            calls.append(cmd)
        return CommandResult(0, replies.get(tuple(cmd[:2]), "{}"), "")

    return run


_CODEX_SOL_MED = ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium")


def test_pick_via_quota_formats_model_and_effort_or_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_codex(argv: Sequence[str]) -> CommandResult:
        seen.append(list(argv))
        return CommandResult(
            0, '{"kind": "codex", "model": "gpt-6.2-sol", "effort": "high"}', ""
        )

    assert quota_select.pick_via_quota("build", quota_runner=fake_codex) == (
        "codex",
        ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=high"),
    )
    assert seen == [["pick", "--task", "build"]]

    def codex_null(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(0, '{"kind": "codex", "model": null, "effort": null}', "")

    assert quota_select.pick_via_quota(
        "oversee", role="route", quota_runner=codex_null
    ) == ("codex", _CODEX_SOL_MED)

    def codex_effort_only(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(
            0, '{"kind": "codex", "model": null, "effort": "high"}', ""
        )

    assert quota_select.pick_via_quota("build", quota_runner=codex_effort_only) == (
        "codex",
        ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=high"),
    )

    def fake_claude(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(
            0, '{"agent": "claude", "model": "claude-opus-5-5", "effort": "low"}', ""
        )

    assert quota_select.pick_via_quota("review", quota_runner=fake_claude) == (
        "claude",
        ("--model", "claude-opus-5-5", "--effort", "low"),
    )

    def fail_runner(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(3, '{"agent": null, "reason": "none"}', "")

    assert quota_select.pick_via_quota("build", quota_runner=fail_runner) is None

    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert quota_select.pick_via_quota("build") is None


def test_select_host_prefers_explicit_then_quota_then_overseer_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    called: list[bool] = []

    def bomb(_argv: Sequence[str]) -> CommandResult:
        called.append(True)
        return CommandResult(0, '{"kind": "grok"}', "")

    assert quota_select.select_host(
        quota_select.SelectContext("build", "build", "codex", quota_runner=bomb)
    ) == ("codex", _CODEX_SOL_MED)
    assert called == []

    assert quota_select.select_host(
        quota_select.SelectContext("oversee", "oversee", "agy", quota_runner=bomb)
    ) == ("agy", ("--model", quota_select.OVERSEE_AGY_MODEL))

    assert quota_select.select_host(
        quota_select.SelectContext(
            "build", "build", environ={"CLAUDE_CODE_SESSION_ID": "s1"}
        )
    ) == ("claude", ())

    assert quota_select.select_host(
        quota_select.SelectContext("build", "build", environ={"ANTIGRAVITY_AGENT": "1"})
    ) == ("agy", ("--model", quota_select.WORKER_AGY_MODEL))

    herdr = _fake_herdr(
        [
            {"name": "oversee", "agent": "claude", "pane_id": "w1:p1"},
            {"name": "ovr-ap", "agent": "grok", "pane_id": "w2:p2"},
        ]
    )
    assert quota_select.select_host(
        quota_select.SelectContext(
            "build", "build", environ={"HERDR_PANE_ID": "w2:p2"}, herdr=herdr
        )
    ) == ("grok", ())
    assert quota_select.select_host(
        quota_select.SelectContext(
            "oversee", "route", environ={}, herdr=herdr, division_agent="ovr-ap"
        )
    ) == ("grok", ())
    assert quota_select.select_host(
        quota_select.SelectContext("oversee", "oversee", environ={}, herdr=herdr)
    ) == ("claude", ())


def test_prompts_dispatch_and_spawn_wire_opt_in_quota_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)

    assert prompts.pick_oversee_host(
        "route", None, environ={"CODEX_THREAD_ID": "t1"}
    ) == ("codex", _CODEX_SOL_MED)
    assert prompts.pick_oversee_host("oversee", "codex", environ={}) == (
        "codex",
        _CODEX_SOL_MED,
    )

    repo = tmp_path / "demo-repo"
    (repo / ".git").mkdir(parents=True)

    calls: list[list[str]] = []

    def fake_quota(_argv: Sequence[str]) -> CommandResult:
        return CommandResult(
            0, '{"kind": "codex", "model": "gpt-6.2-sol", "effort": "medium"}', ""
        )

    res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(repo), "Audit flags", mode="investigate"),
        runner=_fake_herdr([], calls),
        quota_runner=fake_quota,
        environ={},
    )
    assert res.error == ""
    assert res.kind == "codex"
    start_cmd = next(c for c in calls if c[:2] == ["agent", "start"])
    assert start_cmd[start_cmd.index("--kind") + 1] == "codex"
    assert "-m" in start_cmd
    assert start_cmd[start_cmd.index("-m") + 1] == "gpt-6.2-astra"
    assert "model_reasoning_effort=medium" in start_cmd

    fb_calls: list[list[str]] = []
    fb_res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(repo), "Audit flags", mode="investigate"),
        runner=_fake_herdr([], fb_calls),
        environ={"CLAUDE_CODE_SESSION_ID": "s-ovr"},
    )
    assert fb_res.error == ""
    assert fb_res.kind == "claude"

    tiers = {"T1": (TierTarget("grok", ("--model", "grok-4.7")),)}
    ctx = quota_select.SelectContext("build", "build", quota_runner=fake_quota)
    assert dispatch_batch.resolve_target("T1", tiers, fallback=ctx) == (
        "grok",
        ("--model", "grok-4.7"),
    )
    assert dispatch_batch.resolve_target("T2-build", tiers, fallback=ctx) == (
        "codex",
        ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium"),
    )

    assert quota_select.resolve_spawn_host(
        None, "build", {"ANTIGRAVITY_AGENT": "1"}, _fake_herdr([])
    ) == ("agy", ("--model", quota_select.WORKER_AGY_MODEL))
    assert quota_select.resolve_spawn_host(
        None, "build", {}, _fake_herdr([]), quota_runner=fake_quota
    ) == ("codex", ("-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=medium"))
    assert (
        quota_select.resolve_spawn_host("bogus", "build", {}, _fake_herdr([])) is None
    )


def _reply(kind: str, scores: list[dict[str, object]]):
    payload = json.dumps({"kind": kind, "model": "m", "effort": "e", "scores": scores})
    return lambda _argv: CommandResult(0, payload, "")


def test_excluded_pick_gives_way_to_the_best_scored_other_host() -> None:
    scores: list[dict[str, object]] = [
        {"agent": "agy", "value": 2.0, "skipped": None},
        {"agent": "codex", "value": 9.0, "skipped": None},
        {"agent": "claude", "value": 5.0, "skipped": "no quota"},
        {"agent": "grok", "value": 3.0, "skipped": None},
    ]
    picked = quota_select.pick_via_quota(
        "oversee",
        role="oversee",
        quota_runner=_reply("codex", scores),
        exclude=("codex",),
    )
    assert picked == ("grok", ())


def test_excluded_pick_uses_role_default_model_flags_and_none_when_nothing_left() -> (
    None
):
    scores: list[dict[str, object]] = [
        {"agent": "codex", "value": 9.0, "skipped": None},
        {"agent": "agy", "value": 1.0, "skipped": None},
    ]
    runner = _reply("codex", scores)
    assert quota_select.pick_via_quota(
        "oversee", role="route", quota_runner=runner, exclude=("codex",)
    ) == ("agy", ("--model", quota_select.DIVISION_AGY_MODEL))
    assert (
        quota_select.pick_via_quota(
            "build", quota_runner=runner, exclude=("codex", "agy")
        )
        is None
    )


def test_a_pick_outside_exclude_keeps_its_own_model() -> None:
    picked = quota_select.pick_via_quota(
        "build", quota_runner=_reply("claude", []), exclude=("codex",)
    )
    assert picked == ("claude", ("--model", "m", "--effort", "e"))
