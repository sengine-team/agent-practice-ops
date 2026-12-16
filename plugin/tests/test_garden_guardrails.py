"""Tests for level-3 guardrail worker dispatch in ``agent_ops.garden_guardrails``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import briefs, desk_hook, division_pause, garden_escalate, handoffs
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _setup_ap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    cfg = tmp_path / "cfg" / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(
        '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n',
        encoding="utf-8",
    )
    return []


def _run_l3(
    findings: Sequence[str],
    calls: list[list[str]],
    res: CommandResult,
    *,
    dry_run_l3: bool = False,
) -> None:
    def fake(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return res

    for now, dry in ((1000.0, False), (8200.0, False), (15400.0, dry_run_l3)):
        _ = garden_escalate.escalate(
            "agent-practice", findings, now=now, dry_run=dry, exec_fn=fake
        )


def test_level3_dispatch_cooldown_and_info_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _setup_ap(tmp_path, monkeypatch)
    ok = CommandResult(0, stdout="dispatched ao-guard-1a2b (d-20261214-1200-abcd)\n")
    finding = "events: tick-spawn-failed x4"
    _run_l3([finding], calls, ok)

    assert calls[0][:3] == ["agent-ops", "dispatch", "agent-practice-ops"]
    assert calls[0][4:] == ["--mode", "build"]
    assert all(tok in calls[0][3] for tok in ("garden-guardrails", "3 passes", finding))
    info = [
        b
        for b in briefs.list_briefs("agent-practice")
        if "guardrail" in b.title.lower()
    ]
    assert [(b.severity, "d-20261214-1200-abcd" in b.summary) for b in info] == [
        ("info", True)
    ]
    saved = json.loads(
        garden_escalate.escalate_path("agent-practice").read_text("utf-8")
    )
    assert "events: tick-spawn-failed" in saved["guardrails"]

    def fake(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return ok

    _ = garden_escalate.escalate(
        "agent-practice", [finding], now=15400.0 + 3 * 86400, exec_fn=fake
    )
    assert len(calls) == 1
    _ = garden_escalate.escalate(
        "agent-practice", [finding], now=15400.0 + 7 * 86400 + 1, exec_fn=fake
    )
    assert len(calls) == 2


def test_one_per_pass_skills_prune_fallback_and_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _setup_ap(tmp_path, monkeypatch)
    ok = CommandResult(0, stdout="d-20261214-1300-1111\n")
    first, second = "skills: oversee/SKILL.md at 23343 bytes", "events: hook-error x2"
    _run_l3([first, second], calls, ok, dry_run_l3=True)
    assert calls == []

    def fake(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return ok

    _ = garden_escalate.escalate(
        "agent-practice", [first, second], now=15400.0, exec_fn=fake
    )
    assert len(calls) == 1
    assert ("prune-agent-prose" in calls[0][3], "garden-guardrails" in calls[0][3]) == (
        True,
        False,
    )

    def fail(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        return CommandResult(1, stderr="queue rejected")

    _ = garden_escalate.escalate(
        "agent-practice", [first, second], now=22600.0, exec_fn=fail
    )
    assert (len(calls), "garden-guardrails" in calls[1][3]) == (2, True)
    decisions = [
        b for b in briefs.list_briefs("agent-practice") if b.severity == "decision"
    ]
    assert (len(decisions), "events: hook-error" in decisions[0].title) == (1, True)
    h_l3 = next(
        h for h in handoffs.list_handoffs("agent-practice") if h.created == 15400.0
    )
    assert "L3 dispatched d-20261214-1300-1111" in h_l3.message
    assert "L3 remaining (1): events: hook-error" in h_l3.message


def test_level3_preserves_remaining_and_partitions_foreign_divisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    cfg = tmp_path / "cfg" / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(
        '[divisions.agent-practice]\nshort = "ap"\nrepo_prefixes = ["agent-practice-"]\n'
        '[divisions.pdomain]\nshort = "pd"\nrepo_prefixes = ["pdomain-"]\n',
        encoding="utf-8",
    )
    calls: list[list[str]] = []
    woken: list[str] = []
    desk_hook.register(lambda t, _r: (woken.append(t), "awake")[1])
    ok = CommandResult(0, stdout="d-20261215-0800-aaaa\n")
    foreign = "pdomain-site: sprawl 2 fail, 0 warn"
    desk_foreign = (
        "comms: stale pointer >30m [agent:ovr-pd] target=ovr-pd (desk ovr-pd)"
    )
    own_a, own_b = "events: tick-spawn-failed x3", "events: hook-error x2"
    _run_l3([foreign, desk_foreign, own_a, own_b], calls, ok)
    assert len(calls) == 1
    assert "tick-spawn-failed" in calls[0][3]
    assert "pdomain-site" not in calls[0][3]
    h_l3 = next(
        h for h in handoffs.list_handoffs("agent-practice") if h.created == 15400.0
    )
    assert "L3 dispatched d-20261215-0800-aaaa" in h_l3.message
    assert "L3 remaining (3):" in h_l3.message
    assert all(
        tok in h_l3.message for tok in ("events: hook-error", foreign, desk_foreign)
    )
    assert "agent-practice" in woken

    # Next 2h bucket dispatches own_b; foreign findings stay on cooldown (no storm)
    _ = garden_escalate.escalate(
        "agent-practice",
        [foreign, desk_foreign, own_a, own_b],
        now=22600.0,
        exec_fn=lambda a, _c: (calls.append(list(a)), CommandResult(1, stderr="err"))[
            1
        ],
    )
    assert len(calls) == 2
    assert "hook-error" in calls[1][3]
    # Bucket after that: all items (including failed own_b and foreign) are on cooldown -> no new handoff
    before = len(handoffs.list_handoffs("agent-practice"))
    _ = garden_escalate.escalate(
        "agent-practice",
        [foreign, desk_foreign, own_a, own_b],
        now=29800.0,
        exec_fn=lambda a, _c: (calls.append(list(a)), ok)[1],
    )
    assert (len(calls), len(handoffs.list_handoffs("agent-practice"))) == (2, before)

    # Paused division skips escalation dispatch and handoff queueing
    _ = division_pause.change(["agent-practice"], pause=True, now=30000.0)
    _ = garden_escalate.escalate("agent-practice", ["events: new-err x1"], now=37000.0)
    _ = garden_escalate.escalate("agent-practice", ["events: new-err x2"], now=44200.0)
    assert len(handoffs.list_handoffs("agent-practice")) == before
