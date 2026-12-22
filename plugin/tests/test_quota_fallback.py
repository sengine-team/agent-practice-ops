"""Test quota floors and fallback model replacement."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    dispatch_batch,
    dispatch_hosts,
    dispatch_worker,
    oversee_host,
    oversee_target,
    quota_desks,
    quota_host_policy,
    quota_select,
    worker_models,
)
from agent_ops.commands import CommandResult
from agent_ops.declare import Run
from agent_ops.tiers import TierTarget

if TYPE_CHECKING:
    from collections.abc import Sequence


def test_lead_and_worker_selection_skip_a_kind_under_the_quota_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scores = {
        "scores": [
            {"agent": "agy", "left_pct": 0, "skipped": "below 3% left"},
            {"agent": "claude", "left_pct": 40, "value": 0.5, "skipped": None},
            {"agent": "codex", "left_pct": 1, "skipped": "below 3% left"},
        ]
    }
    pick = {
        "kind": "claude",
        "model": "claude-opus-5-5",
        "effort": "low",
        "scores": scores["scores"],
    }

    def runner(args: Sequence[str]) -> CommandResult:
        payload = scores if args[:1] == ["status"] else pick
        return CommandResult(0, json.dumps(payload), "")

    monkeypatch.setattr(quota_desks, "make_runner", lambda *_a: runner)
    assert quota_select.pick_oversee("route", "agy")[0] == "claude"
    assert quota_select.pick_oversee("oversee", "codex")[0] == "claude"
    ctx = quota_select.SelectContext("build", explicit_kind="agy", quota_runner=runner)
    assert quota_select.select_host(ctx)[0] == "claude"
    tier = {"T1": (TierTarget("codex", ("-m", "gpt-6.2-sol")),)}
    assert dispatch_batch.resolve_target("T1", tier, fallback=ctx)[0] == "claude"


def test_codex_pin_skips_a_kind_under_the_quota_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_models, "worker_codex_pin_active", lambda: True)
    monkeypatch.setattr(worker_models, "_check_codex_worker_quota", lambda: 2.0)
    assert worker_models.codex_workers_only() is False
    monkeypatch.setattr(worker_models, "_check_codex_worker_quota", lambda: 27.0)
    assert worker_models.codex_workers_only() is True


def test_pick_skips_a_winner_the_same_reply_marks_under_floor() -> None:
    payload = {
        "kind": "agy",
        "scores": [
            {"agent": "agy", "value": 0.9, "left_pct": 1, "skipped": "below 3% left"},
            {"agent": "codex", "value": 0.4, "left_pct": 50, "skipped": None},
        ],
    }
    picked = quota_select.pick_via_quota(
        "build", quota_runner=lambda _argv: CommandResult(0, json.dumps(payload), "")
    )
    assert picked is not None
    assert picked[0] == "codex"


def test_pool_pick_skips_an_under_floor_selector_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scores = [
        {"agent": "agy", "left_pct": 1, "skipped": None},
        {"agent": "claude", "left_pct": 40, "skipped": None},
        {"agent": "codex", "left_pct": 50, "skipped": None},
    ]

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:1] == ["status"]:
            return CommandResult(0, json.dumps({"scores": scores}), "")
        kind = "agy" if args.count("--exclude") > 1 else "claude"
        payload = {"kind": kind, "model": "m", "effort": "low", "scores": scores}
        return CommandResult(0, json.dumps(payload), "")

    monkeypatch.setattr(quota_desks, "make_runner", lambda *_a: runner)
    assert quota_select.pick_oversee("route")[0] == "claude"


@pytest.mark.parametrize(
    ("used", "allowed"), [(97.999, True), (98.0, True), (98.001, False)]
)
@pytest.mark.parametrize("role", ["oversee", "route"])
def test_standing_desk_launches_through_98_percent_used(
    monkeypatch: pytest.MonkeyPatch, role: str, used: float, allowed: bool
) -> None:
    # Status reports every host against the default 3 percent floor.
    status = [
        {"agent": "codex", "left_pct": 100 - used, "skipped": "below 3% left"},
        {"agent": "claude", "left_pct": 40, "skipped": None},
    ]
    desk = [{**status[0], "skipped": None}, status[1]]

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:1] == ["status"]:
            return CommandResult(0, json.dumps({"scores": status}), "")
        kind = next((k for k in ("codex", "claude") if k not in args), None)
        if kind is None:
            return CommandResult(1, "", "")
        payload = {"kind": kind, "model": "m", "effort": "low", "scores": desk}
        return CommandResult(0, json.dumps(payload), "")

    monkeypatch.setattr(quota_desks, "make_runner", lambda *_a: runner)
    monkeypatch.setattr(quota_desks, "floored_kinds", lambda _task: frozenset())
    expected = "codex" if allowed else "claude"
    assert quota_desks.pick_oversee(role, "codex")[0] == expected
    slot = quota_desks.host_pin.DESK_POOL_KINDS.index("codex")
    pooled = quota_desks.pick_oversee(role, slot=slot)[0]
    assert (pooled == "codex") is allowed


@pytest.mark.parametrize(("used", "allowed"), [(98.0, True), (98.001, False)])
def test_no_desk_starts_when_every_provider_is_over_98_percent(
    monkeypatch: pytest.MonkeyPatch, used: float, allowed: bool
) -> None:
    scores = [
        {"agent": kind, "left_pct": 100 - used, "skipped": "below 3% left"}
        for kind in quota_desks.host_pin.DESK_POOL_KINDS
    ]

    def runner(args: Sequence[str]) -> CommandResult:
        reply = json.dumps({"scores": scores})
        return CommandResult(0 if args[:1] == ["status"] else 1, reply, "")

    monkeypatch.setattr(quota_desks, "make_runner", lambda *_a: runner)
    monkeypatch.setattr(quota_host_policy, "_start_quota", lambda _program: runner)
    monkeypatch.setattr(quota_desks, "floored_kinds", lambda _task: frozenset())
    monkeypatch.setattr(
        quota_host_policy.shutil, "which", lambda _name: "/bin/selector"
    )
    target = oversee_target.OverseeTarget("ap", "ovr-ap", "")
    if allowed:
        assert oversee_host.standing_host(target, "codex", "")[0] == "codex"
        return
    with pytest.raises(oversee_target.OverseeError, match="over the desk usage limit"):
        _ = oversee_host.standing_host(target, "codex", "")


@pytest.mark.parametrize(
    ("used", "allowed"), [(97.0, True), (97.001, False), (98.0, False)]
)
def test_other_tasks_keep_the_three_percent_floor(used: float, allowed: bool) -> None:
    scores = [
        {"agent": "codex", "left_pct": 100 - used, "skipped": None},
        {"agent": "claude", "left_pct": 40, "skipped": None},
    ]
    payload = {"kind": "codex", "model": "m", "effort": "low", "scores": scores}

    def runner(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, json.dumps(payload), "")

    picked = quota_select.pick_via_quota("build", quota_runner=runner)
    assert picked is not None
    assert (picked[0] == "codex") is allowed
    held = quota_host_policy.cached_under_floor("codex", runner, use_quota=True)
    assert held is not allowed


@pytest.mark.parametrize(
    ("role", "kind"), [("oversee", "codex"), ("route", "codex"), ("build", "claude")]
)
def test_fallback_floor_follows_the_role(
    monkeypatch: pytest.MonkeyPatch, role: str, kind: str
) -> None:
    scores = [{"agent": "codex", "left_pct": 2.5}, {"agent": "claude", "left_pct": 40}]
    reply = CommandResult(0, json.dumps({"scores": scores}), "")
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    picked = quota_host_policy.fallback_above_floor(
        role, (), lambda _p: lambda _a: reply, lambda *_a, **_k: (), ("codex", "claude")
    )
    assert picked == (kind, ())


def test_desk_profile_and_reply_check_share_one_floor() -> None:
    path = Path(quota_desks.__file__).with_name("oversee-models.toml")
    tasks = tomllib.loads(path.read_text(encoding="utf-8"))["tasks"]
    assert tasks["oversee"]["min_left_pct"] == 2
    assert quota_host_policy.DESK_MIN_LEFT_PCT == 2


def test_next_best_skips_a_low_score_when_skipped_is_null() -> None:
    payload = {
        "kind": "agy",
        "scores": [
            {"agent": "agy", "value": 9, "left_pct": 1, "skipped": None},
            {"agent": "claude", "value": 1, "left_pct": 40, "skipped": None},
        ],
    }
    picked = quota_select.pick_via_quota(
        "build", quota_runner=lambda _argv: CommandResult(0, json.dumps(payload), "")
    )
    assert picked is not None
    assert picked[0] == "claude"


def test_blocked_fallback_skips_every_kind_under_the_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scores = {
        "scores": [
            {"agent": "codex", "left_pct": 0, "skipped": "below 3% left"},
            {"agent": "agy", "left_pct": 1, "skipped": None},
            {"agent": "claude", "left_pct": 40, "skipped": None},
        ]
    }

    def runner(args: Sequence[str]) -> CommandResult:
        if args[:1] == ["status"]:
            return CommandResult(0, json.dumps(scores), "")
        return CommandResult(1, "", "")

    monkeypatch.setattr(quota_host_policy, "_start_quota", lambda _program: runner)
    ctx = quota_select.SelectContext(
        "build",
        explicit_kind="codex",
        quota_runner=runner,
        herdr=lambda _: CommandResult(0, '{"result":{"agents":[]}}', ""),
    )
    assert quota_select.select_host(ctx)[0] == "claude"


def test_route_and_worker_drop_a_model_the_replacement_does_not_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_models, "codex_workers_only", lambda: False)
    monkeypatch.setattr(worker_models, "codex_pin_applies", lambda _kind: False)
    monkeypatch.setattr(
        quota_select,
        "active_override",
        lambda _role, **_hints: ("agy", ("--model", "gemini-4-neon-low")),
    )
    monkeypatch.setattr(
        quota_host_policy,
        "cached_under_floor",
        lambda kind, _runner, *, use_quota: kind == "agy",
    )
    monkeypatch.setattr(
        quota_select,
        "oversee_host",
        lambda *_a: ("agy", ("--model", "gemini-4-neon-low")),
    )
    monkeypatch.setattr(
        quota_desks,
        "pick_oversee",
        lambda *_a, **_k: (
            "claude",
            ("--model", "claude-sonnet-5-5", "--effort", "low"),
        ),
    )
    monkeypatch.setattr(
        quota_select,
        "select_host",
        lambda _ctx: ("claude", ("--model", "claude-sonnet-5-5", "--effort", "low")),
    )
    run = Run("r-1", "goal", 1.0, 200.0, 100.0, 1, worker_model="gemini-4-neon-low")
    kind, args, fallback = dispatch_hosts.route_host(
        run, {}, lambda _a: CommandResult(0)
    )
    assert kind == "claude"
    assert "gemini-4-neon-low" not in args
    assert fallback is False
    unit = Run(
        "r-1",
        "goal",
        1.0,
        200.0,
        100.0,
        1,
        worker_kind="claude",
        worker_model="gemini-4-neon-low",
    )
    monkeypatch.setattr(
        quota_select,
        "resolve_spawn_host",
        lambda *_a, **_k: (
            "claude",
            ("--model", "claude-sonnet-5-5", "--effort", "low"),
        ),
    )
    hosted = dispatch_hosts.unit_host(
        unit, None, "build", {}, lambda _a: CommandResult(0)
    )
    assert hosted is not None
    assert hosted[0] == "claude"
    assert "gemini-4-neon-low" not in hosted[1]
    assert hosted[2] is False
    opts = dispatch_worker.DispatchOptions(
        repo="repo", task="task", kind="agy", model="gemini-4-neon-low"
    )
    chosen, flags, allow = dispatch_worker.worker_host(
        opts, quota_select.SelectContext("build")
    )
    assert chosen == "claude"
    assert "gemini-4-neon-low" not in flags
    assert allow is False
