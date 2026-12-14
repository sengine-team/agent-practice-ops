"""Tests for level-3 guardrail worker dispatch in ``agent_ops.garden_guardrails``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import briefs, garden_escalate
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
