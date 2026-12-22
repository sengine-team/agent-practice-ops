"""Tests for level-3 guardrail worker dispatch in ``agent_ops.garden_guardrails``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    desk_hook,
    division_pause,
    divisions,
    garden_comms,
    garden_escalate,
    handoffs,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def _setup_ap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str = ""
) -> list[list[str]]:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    cfg = tmp_path / "cfg" / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    base = '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
    _ = cfg.write_text(base + extra, encoding="utf-8")
    return []


def _exec(calls: list[list[str]], res: CommandResult):
    def fake(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return res

    return fake


def _run_l3(
    findings: Sequence[str],
    calls: list[list[str]],
    res: CommandResult,
    *,
    dry_run_l3: bool = False,
) -> None:
    fake = _exec(calls, res)
    for now, dry in ((1000.0, False), (8200.0, False), (15400.0, dry_run_l3)):
        _ = garden_escalate.escalate(
            "agent-practice", findings, now=now, dry_run=dry, exec_fn=fake
        )


@pytest.mark.parametrize(
    ("receipt", "verb"), [("launched d", "dispatched"), ("queued q", "queued")]
)
def test_level3_dispatch_cooldown_without_info_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, receipt: str, verb: str
) -> None:
    calls = _setup_ap(tmp_path, monkeypatch)
    ok = CommandResult(
        0,
        stdout=(
            "ignoring stale dispatch d-20261214-1100-dead\n"
            f"dispatch-receipt {receipt}-20261214-1200-abcd\n"
        ),
    )
    finding = "events: tick-spawn-failed x4"
    _run_l3([finding], calls, ok)

    assert calls[0][:3] == ["agent-ops", "dispatch", "agent-practice-ops"]
    assert calls[0][4:] == ["--mode=build", "--scope=existing-module-fix", "--receipt"]
    assert all(tok in calls[0][3] for tok in ("garden-guardrails", "3 passes", finding))
    assert not any(
        b.severity == "info"
        for b in briefs.list_briefs("agent-practice", include_resolved=True)
    )

    expected = f"{verb} {receipt[-1]}-20261214-1200-abcd"
    assert f"L3 {expected}" in handoffs.list_handoffs("agent-practice")[0].message
    saved = json.loads(
        garden_escalate.escalate_path("agent-practice").read_text("utf-8")
    )
    assert "events: tick-spawn-failed" in saved["guardrails"]

    fake = _exec(calls, ok)
    _ = garden_escalate.escalate(
        "agent-practice", [finding], now=15400.0 + 3 * 86400, exec_fn=fake
    )
    assert len(calls) == 1
    _ = garden_escalate.escalate(
        "agent-practice", [finding], now=15400.0 + 7 * 86400 + 1, exec_fn=fake
    )
    assert len(calls) == 2


@pytest.mark.parametrize(
    "output", [None, "", "dispatch-receipt launched d-20261214-1300-1111\n" * 2]
)
def test_one_per_pass_skills_prune_fallback_and_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str | None
) -> None:
    calls = _setup_ap(tmp_path, monkeypatch)
    ok = CommandResult(0, stdout="dispatch-receipt launched d-20261214-1300-1111\n")
    first, second = "skills: oversee/SKILL.md at 23343 bytes", "events: hook-error x2"
    _run_l3([first, second], calls, ok, dry_run_l3=True)
    assert calls == []

    _ = garden_escalate.escalate(
        "agent-practice", [first, second], now=15400.0, exec_fn=_exec(calls, ok)
    )
    assert len(calls) == 1
    assert "prune-agent-prose" in calls[0][3]
    assert "garden-guardrails" not in calls[0][3]

    fail = _exec(
        calls,
        CommandResult(1, stderr="queue rejected")
        if output is None
        else CommandResult(0, stdout=output or "dispatched old d-20261214-1300-1111\n"),
    )
    _ = garden_escalate.escalate(
        "agent-practice", [first, second], now=22600.0, exec_fn=fail
    )
    assert (len(calls), "garden-guardrails" in calls[1][3]) == (2, True)
    decisions = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "decision"
    ]
    assert (len(decisions), "events: hook-error" in decisions[0].title) == (1, True)
    h_l3 = next(
        h
        for h in handoffs.list_handoffs("agent-practice", include_done=True)
        if h.created == 15400.0
    )
    assert "L3 dispatched d-20261214-1300-1111" in h_l3.message
    assert "L3 remaining (1): events: hook-error" in h_l3.message
    _ = garden_escalate.escalate(
        "agent-practice", [first, second], now=29800.0, exec_fn=fail
    )
    assert len(calls) == 2
    assert (
        sum(
            b.severity == "info" and "guardrail" in b.title
            for b in briefs.list_briefs("agent-practice")
        )
        == 0
    )


def test_level3_preserves_remaining_and_partitions_foreign_divisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pd = '[divisions.scans]\nshort = "pd"\nrepo_prefixes = ["scans-"]\n'
    calls = _setup_ap(tmp_path, monkeypatch, pd)
    woken: list[str] = []
    desk_hook.register(lambda t, _r: (woken.append(t), "awake")[1])
    ok = CommandResult(0, stdout="dispatch-receipt launched d-20261215-0800-aaaa\n")
    foreign = "scans-site: sprawl 2 fail, 0 warn"
    cf = "dispatch-worktree: conflict in scans-site (dispatch/d-1: a.py)"
    desk_foreign = (
        "comms: stale pointer >30m [agent:ovr-pd] target=ovr-pd (desk ovr-pd)"
    )
    loaded, owner = divisions.load_divisions(), garden_comms.finding_owner
    oc = "dispatch-worktree: conflict in agent-practice-ops (dispatch/d-2: a.py)"
    assert owner(cf, cf, "agent-practice", loaded) == "scans"
    assert owner(oc, oc, "agent-practice", loaded) == "agent-practice"
    own_a, own_b = "events: tick-spawn-failed x3", "events: hook-error x2"
    batch = [foreign, cf, oc, desk_foreign, own_a, own_b]
    _run_l3(batch, calls, ok)
    assert (len(calls), "tick-spawn-failed" in calls[0][3]) == (1, True)
    assert "scans-site" not in calls[0][3]
    h_l3 = next(
        h for h in handoffs.list_handoffs("agent-practice") if h.created == 15400.0
    )
    assert "L3 dispatched d-20261215-0800-aaaa" in h_l3.message
    assert "L3 remaining (5):" in h_l3.message
    assert all(
        tok in h_l3.message
        for tok in ("events: hook-error", foreign, cf, oc, desk_foreign)
    )
    assert "agent-practice" in woken

    # Next 2h bucket dispatches own_b; foreign findings stay on cooldown (no storm)
    _ = garden_escalate.escalate(
        "agent-practice",
        batch,
        now=22600.0,
        exec_fn=_exec(calls, CommandResult(1, stderr="err")),
    )
    assert (len(calls), "hook-error" in calls[1][3]) == (2, True)
    # Bucket after that: all items (including failed own_b and foreign) are on cooldown -> no new handoff
    before = len(handoffs.list_handoffs("agent-practice"))
    _ = garden_escalate.escalate(
        "agent-practice", batch, now=29800.0, exec_fn=_exec(calls, ok)
    )
    assert (len(calls), len(handoffs.list_handoffs("agent-practice"))) == (2, before)

    # Paused division skips escalation dispatch and handoff queueing
    _ = division_pause.change(["agent-practice"], pause=True, now=30000.0)
    _ = garden_escalate.escalate("agent-practice", ["events: new-err x1"], now=37000.0)
    _ = garden_escalate.escalate("agent-practice", ["events: new-err x2"], now=44200.0)
    assert len(handoffs.list_handoffs("agent-practice")) == before


def test_unactioned_handoff_stays_with_lead_not_guardrail_builder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _setup_ap(tmp_path, monkeypatch)
    stuck = (
        "handoff: delivered without action for 30m [agent-practice] "
        "h-20261214-1032-64a0 — Surface unactioned Proposed items"
    )
    _run_l3([stuck], calls, CommandResult(0, stdout="d-20261218-0446-ce79\n"))

    assert calls == []
    latest = max(handoffs.list_handoffs("agent-practice"), key=lambda h: h.created)
    assert "L3 dispatched" not in latest.message
    assert "L3 remaining (1):" in latest.message
    assert "h-20261214-1032-64a0" in latest.message


def test_unacked_inbox_stays_with_lead_not_guardrail_builder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _setup_ap(tmp_path, monkeypatch)
    _run_l3(
        ["comms: unacked inbox >2h [agent-practice] x7"],
        calls,
        CommandResult(0, stdout="d-x\n"),
    )

    assert calls == []
    latest = max(handoffs.list_handoffs("agent-practice"), key=lambda h: h.created)
    assert "L3 dispatched" not in latest.message
    assert "unacked inbox" in latest.message
