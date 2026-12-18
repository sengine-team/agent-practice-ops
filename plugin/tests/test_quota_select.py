"""Tests for opt-in agent-practice-quota-select integration and overseer fallback."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr as _dispatch_herdr
from _dispatch_helpers import init_repo
from agent_ops import (
    cli,
    dispatch_batch,
    dispatch_worker,
    prompts,
    quota_desks,
    quota_select,
)
from agent_ops.commands import CommandResult
from agent_ops.tiers import TierTarget

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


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
_CODEX_SOL_LOW = (*_CODEX_SOL_MED[:-1], "model_reasoning_effort=low")
_CODEX_SOL_HIGH = (*_CODEX_SOL_MED[:-1], "model_reasoning_effort=high")
_CLAUDE_OPUS_LOW = ("--model", "claude-opus-5-5", "--effort", "low")
_GROK_WORKER = (
    "--model",
    "grok-4.7[fast=false,context=500k]",
    "--reasoning-effort",
    "medium",
)
_GROK_HIGH = ("--model", "grok-4.7", "--reasoning-effort", "high")


@pytest.mark.parametrize(
    ("agent", "model", "effort", "flags", "worker_flags"),
    [
        ("codex", "gpt-6.2-sol", "high", _CODEX_SOL_HIGH, _CODEX_SOL_LOW),
        ("codex", None, None, _CODEX_SOL_MED, _CODEX_SOL_LOW),
        ("codex", None, "high", _CODEX_SOL_HIGH, _CODEX_SOL_LOW),
        ("claude", "claude-opus-5-5", "low", _CLAUDE_OPUS_LOW, _CLAUDE_OPUS_LOW),
        ("grok", "grok-4.7", None, _GROK_HIGH, _GROK_WORKER),
        ("grok", "grok-4.7", "medium", (*_GROK_HIGH[:-1], "medium"), _GROK_WORKER),
        (
            "agy",
            "gemini-4-neon-high",
            "high",
            ("--model", "gemini-4-neon-high", "--effort", "high"),
            ("--model", "gemini-4-neon-low"),
        ),
    ],
)
def test_quota_and_override_format_model_and_effort(
    monkeypatch: pytest.MonkeyPatch,
    agent: str,
    model: str | None,
    effort: str | None,
    flags: tuple[str, ...],
    worker_flags: tuple[str, ...],
) -> None:
    data = {"active": True, "agent": agent, "model": model, "effort": effort}
    if effort is None:
        del data["effort"]
    calls: list[list[str]] = []

    def quota(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        return CommandResult(0, json.dumps(data), "")

    monkeypatch.setattr(quota_select.shutil, "which", lambda _name: "/test/agent-quota")
    monkeypatch.setattr(quota_select, "make_runner", lambda *_args, **_kwargs: quota)
    assert quota_select.active_override("route") == (agent, flags)
    assert calls == [["override", "show", "--json", "--no-refresh"]]
    if agent == "agy":
        for role in ("build", "garden", "review", "investigate"):
            assert quota_select.active_override(role, hints=("fast", "low")) == (
                agent,
                flags,
            )
    assert quota_select.pick_via_quota("build", quota_runner=quota) == (
        agent,
        worker_flags,
    )
    assert calls[-1] == ["pick", "--task", "build"]


def test_pick_via_quota_returns_none_when_runner_fails_or_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = CommandResult(3, '{"agent": null}', "")
    assert quota_select.pick_via_quota("build", quota_runner=lambda _: failed) is None
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert quota_select.pick_via_quota("build") is None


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
        ("claude", _CLAUDE_OPUS_LOW),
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


def test_general_staff_stays_on_neon_low_across_repeated_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: _profile_quota(set(), calls)
    )
    picks = {quota_select.pick_oversee("oversee", slot=i) for i in range(9)}
    assert picks == {("agy", ("--model", "gemini-4-neon-low"))}
    assert all(c[c.index("--strength") + 1] == "balanced" for c in calls)


def test_general_staff_falls_back_when_agy_quota_is_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        quota_desks, "make_runner", lambda *_a: _profile_quota({"agy"}, calls)
    )
    assert quota_select.pick_oversee("oversee", slot=3) == ("claude", _CLAUDE_OPUS_LOW)
    assert quota_select.pick_desk_fallback("oversee") == ("claude", _CLAUDE_OPUS_LOW)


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
    assert calls == []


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


@pytest.mark.parametrize("mode", ["build", "garden", "review", "investigate"])
@pytest.mark.parametrize("source", ["explicit", "fallback", "quota", "old quota"])
@pytest.mark.parametrize(
    ("strength", "effort", "model"),
    [
        ("", "", "gemini-4-neon-low"),
        ("light", "", "gemini-4-hydrogen-medium"),
        ("fast", "", "gemini-4-hydrogen-medium"),
        ("balanced", "", "gemini-4-neon-low"),
        ("balanced", "medium", "gemini-4-neon-medium"),
        ("max", "", "gemini-4-neon-low"),
        ("frontier", "", "gemini-4-neon-low"),
        ("light", "high", "gemini-4-neon-high"),
        ("light", "medium", "gemini-4-hydrogen-medium"),
    ],
)
def test_agy_worker_tier_comes_from_request(
    mode: str, source: str, strength: str, effort: str, model: str
) -> None:
    def quota(args: Sequence[str]) -> CommandResult:
        if source == "fallback":
            return CommandResult(1, "", "quota unavailable")
        if source == "old quota" and len(args) > 3:
            return CommandResult(2, "", "unknown option --strength")
        return CommandResult(
            0, '{"kind":"agy","model":"gemini-4-neon-high","effort":"high"}', ""
        )

    ctx = quota_select.SelectContext(
        mode,
        mode,
        explicit_kind="agy" if source == "explicit" else None,
        quota_runner=quota,
        strength=strength,
        effort=effort,
    )
    effort_args = ("--effort", effort) if effort else ()
    assert quota_select.select_host(ctx) == ("agy", ("--model", model, *effort_args))


def test_excluded_pick_preserves_agy_worker_strength() -> None:
    runner = _reply("codex", [{"agent": "agy", "value": 1.0}])
    assert quota_select.pick_via_quota(
        "garden",
        role="garden",
        quota_runner=runner,
        exclude=("codex",),
        hints=("light", ""),
    ) == ("agy", ("--model", "gemini-4-hydrogen-medium"))


@pytest.mark.parametrize(
    ("mode", "flags", "model"),
    [
        ("garden", ["--strength=light"], "gemini-4-hydrogen-medium"),
        ("review", [], "gemini-4-neon-low"),
        ("investigate", [], "gemini-4-neon-low"),
    ],
)
def test_dispatch_uses_the_agy_model_for_the_requested_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    flags: list[str],
    model: str,
) -> None:
    repo = init_repo(tmp_path)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        dispatch_worker, "make_runner", lambda _n: _dispatch_herdr(calls)
    )
    argv = ["dispatch", str(repo), "Read docs", f"--mode={mode}", "--kind=agy"]
    assert cli.main([*argv, *flags]) == 0
    start = next(a for a in calls if a[:2] == ["agent", "start"])
    assert start[start.index("--model") + 1] == model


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
    ) == ("codex", _CODEX_SOL_LOW)
    assert quota_select.select_host(
        quota_select.SelectContext(
            "build", "build", "codex", quota_runner=bomb, effort="high"
        )
    ) == ("codex", _CODEX_SOL_HIGH)
    assert called == []

    assert quota_select.select_host(
        quota_select.SelectContext("oversee", "oversee", "agy", quota_runner=bomb)
    ) == ("agy", ("--model", "gemini-4-neon-low"))

    assert quota_select.select_host(
        quota_select.SelectContext(
            "build", "build", environ={"CLAUDE_CODE_SESSION_ID": "s1"}
        )
    ) == ("claude", _CLAUDE_OPUS_LOW)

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
    ) == ("grok", _GROK_WORKER)
    assert quota_select.select_host(
        quota_select.SelectContext(
            "oversee", "route", environ={}, herdr=herdr, division_agent="ovr-ap"
        )
    ) == ("grok", _GROK_HIGH)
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
    assert start_cmd[start_cmd.index("-m") + 1] == "gpt-6.2-sol"
    assert "model_reasoning_effort=low" in start_cmd

    fb_res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(str(repo), "Audit flags", mode="investigate"),
        runner=_dispatch_herdr([]),
        environ={"CLAUDE_CODE_SESSION_ID": "s-ovr"},
    )
    assert fb_res.error == ""
    assert fb_res.kind == "claude"

    tiers = {"T1": (TierTarget("grok", ("--model", "grok-4.7")),)}
    ctx = quota_select.SelectContext("build", "build", quota_runner=fake_quota)
    assert dispatch_batch.resolve_target("T1", tiers, fallback=ctx) == (
        "grok",
        (*_GROK_HIGH[:-1], "medium"),
    )
    assert dispatch_batch.resolve_target("T2-build", tiers, fallback=ctx) == (
        "codex",
        _CODEX_SOL_LOW,
    )

    assert quota_select.resolve_spawn_host(
        None, "build", {"ANTIGRAVITY_AGENT": "1"}, _fake_herdr([])
    ) == ("agy", ("--model", quota_select.WORKER_AGY_MODEL))
    assert quota_select.resolve_spawn_host(
        None, "build", {}, _fake_herdr([]), quota_runner=fake_quota
    ) == ("codex", _CODEX_SOL_LOW)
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
    assert picked == ("grok", _GROK_HIGH)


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


@pytest.mark.parametrize(
    ("kind", "strength", "effort", "expected"),
    [
        (
            "codex",
            "fast",
            "",
            ("-m", "gpt-6.1-terra", "-c", "model_reasoning_effort=medium"),
        ),
        ("claude", "fast", "", ("--model", "claude-sonnet-5-5", "--effort", "medium")),
        ("claude", "frontier", "", ("--model", "claude-fable-5-2", "--effort", "low")),
        ("claude", "", "high", (*_CLAUDE_OPUS_LOW[:-1], "high")),
        ("grok", "", "", _GROK_WORKER),
        ("grok", "", "high", (*_GROK_WORKER[:-1], "high")),
    ],
)
def test_explicit_worker_provider_applies_tier_and_effort(
    kind: str, strength: str, effort: str, expected: tuple[str, ...]
) -> None:
    ctx = quota_select.SelectContext(
        "build", explicit_kind=kind, strength=strength, effort=effort
    )
    assert quota_select.select_host(ctx) == (kind, expected)


def test_frontier_prefers_available_astra_and_accepts_explicit_fable() -> None:
    runner = _reply("claude", [{"agent": "codex", "value": 1.0, "skipped": None}])
    ctx = quota_select.SelectContext("build", strength="frontier", quota_runner=runner)
    assert quota_select.select_host(ctx) == (
        "codex",
        ("-m", "gpt-6.3-astra", "-c", "model_reasoning_effort=low"),
    )
    assert quota_select.pick_via_quota(
        "build", hints=("frontier", ""), quota_runner=runner, exclude=("codex",)
    ) == ("claude", ("--model", "claude-fable-5-2", "--effort", "low"))


@pytest.mark.parametrize("mode", ["research", "consult", "plan"])
def test_spawn_uses_neon_low_when_quota_returns_neon_high(mode: str) -> None:
    result = CommandResult(
        0, '{"kind":"agy","model":"gemini-4-neon-high","effort":"high"}', ""
    )
    for kind in (None, "agy"):
        assert quota_select.resolve_spawn_host(
            kind, mode, {}, _fake_herdr([]), quota_runner=lambda _: result
        ) == ("agy", ("--model", "gemini-4-neon-low"))
