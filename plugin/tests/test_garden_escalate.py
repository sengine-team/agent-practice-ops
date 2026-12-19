"""Tests for ``agent-ops garden --escalate`` consecutive-pass escalation."""

from __future__ import annotations

import argparse
import json
import time
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    desk_hook,
    garden,
    garden_cli,
    garden_comms,
    garden_escalate,
    garden_guardrails,
    garden_host,
    handoffs,
    paths,
    wake,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_escalation_receipt_uses_findings_across_buckets() -> None:
    div = "agent-practice"
    entries = [
        garden_escalate.Entry(key, key, 2, 1000.0)
        for key in ("events: tick-spawn-failed", "events: hook-error")
    ]
    digest = garden_escalate.escalate_path(div, "md")
    empty = garden_guardrails.Level3Result([], [])
    first = garden_guardrails.queue_escalation_handoff(
        div, entries, empty, digest, 8200.0
    )
    repeat = garden_guardrails.queue_escalation_handoff(
        div, entries[::-1], empty, digest, 15400.0
    )
    changed = garden_guardrails.queue_escalation_handoff(
        div, entries[:1], empty, digest, 15400.0
    )
    assert first == repeat != changed
    assert len(handoffs.list_handoffs(div)) == 2


def test_garden_replay_does_not_escalate_its_own_notices() -> None:
    div = "agent-practice"
    entry = garden_escalate.Entry("events: example", "events: example", 2, 100.0)
    wakes: list[str] = []
    desk_hook.register(lambda _target, reason: (wakes.append(reason), "awake")[1])
    receipt = garden_guardrails.queue_escalation_handoff(
        div,
        [entry],
        garden_guardrails.Level3Result([], []),
        garden_escalate.escalate_path(div, "md"),
        100.0,
    )
    assert receipt
    forwarded = f"New handoff queued for division `{div}`:\n- {receipt}: **Garden escalation (1 L2, 0 L3)**"
    _ = handoffs.add_handoff(
        handoffs.HandoffInput(div, "Message for ovr-ap", forwarded, inbox=True),
        now=101,
        receipt="h-message-garden-test",
    )
    historical = (
        f"handoff: stuck >30m [{div}] {receipt} — Garden escalation (1 L2, 0 L3)"
    )
    initial = handoffs.list_handoffs(div, include_done=True)
    for tick in range(10):
        now = 8000 + tick * 7200
        findings = wake.scan_stuck_handoffs(paths.state_dir(), now=now)
        findings.extend(garden_comms.scan_comms(paths.state_dir(), {}, now=now))
        assert findings == []
        assert garden_escalate.escalate(div, [historical, *findings], now=now) == []
    assert handoffs.list_handoffs(div, include_done=True) == initial
    assert briefs.list_briefs(div) == []
    assert len(wakes) == 2


def test_escalation_climb_drop_back_and_dedupe() -> None:
    div, ev = "agent-practice", "events: tick-spawn-failed"
    unit = "systemd: failed user unit foo.service (repo: /r)"
    brief_row = "brief [agent-practice | decision] Open: msg (b-1)"
    stale_row = "stale brief [agent-practice | decision] Old (b-2, 4d old)"
    woken: list[tuple[str, str]] = []
    desk_hook.register(lambda t, r: (woken.append((t, r)), "awake")[1])

    e1 = garden_escalate.escalate(
        div, [f"{ev} x2", unit, brief_row, stale_row], now=1000.0
    )
    assert [(e.key, e.passes) for e in e1] == [(ev, 1), (unit, 1)]
    assert (briefs.list_briefs(div), handoffs.list_handoffs(div), woken) == ([], [], [])

    e2 = garden_escalate.escalate(div, [f"{ev} x21", unit, stale_row], now=8200.0)
    assert [(e.key, e.passes) for e in e2] == [(ev, 2), (unit, 2)]
    assert briefs.list_briefs(div) == []
    h2 = handoffs.list_handoffs(div)
    assert len(h2) == 1
    assert all(tok in h2[0].message for tok in (ev, unit, "escalate-agent-practice.md"))
    assert woken == [(div, f"handoff {h2[0].id}")]

    e2_rerun = garden_escalate.escalate(div, [unit, f"{ev} x21"], now=8500.0)
    assert {e.key: e.passes for e in e2_rerun} == {ev: 2, unit: 2}
    assert (len(handoffs.list_handoffs(div)), len(woken)) == (1, 1)

    e3 = garden_escalate.escalate(div, [f"{ev} x30"], now=15400.0)
    assert [(e.key, e.passes) for e in e3] == [(ev, 3)]
    decisions = [b for b in briefs.list_briefs(div) if b.severity == "decision"]
    assert len(decisions) == 1
    assert ev in decisions[0].title
    assert "garden-guardrails" in decisions[0].summary
    assert len(handoffs.list_handoffs(div)) == 2
    saved = json.loads(garden_escalate.escalate_path(div).read_text("utf-8"))
    assert list(saved["findings"]) == [ev]

    e4 = garden_escalate.escalate(div, [f"{ev} x40", unit], now=22600.0)
    assert [(e.key, e.passes) for e in e4] == [(ev, 4), (unit, 1)]
    assert [b.severity for b in briefs.list_briefs(div)].count("decision") == 1
    assert len(handoffs.list_handoffs(div)) == 2

    e5 = garden_escalate.escalate(div, [unit], now=29800.0)
    assert [(e.key, e.passes) for e in e5] == [(unit, 2)]
    assert len(handoffs.list_handoffs(div)) == 3


def test_escalation_dry_run_files_nothing() -> None:
    div, ev = "agent-practice", "events: hook-error"
    state_file = garden_escalate.escalate_path(div)

    preview = garden_escalate.escalate(div, [f"{ev} x3"], now=1000.0, dry_run=True)
    assert [(e.key, e.passes) for e in preview] == [(ev, 1)]
    assert (
        state_file.exists(),
        briefs.list_briefs(div),
        handoffs.list_handoffs(div),
    ) == (False, [], [])

    _ = garden_escalate.escalate(div, [f"{ev} x3"], now=1000.0)
    before = state_file.read_text("utf-8")
    p2_dry = garden_escalate.escalate(div, [f"{ev} x9"], now=8200.0, dry_run=True)
    assert [(e.key, e.passes) for e in p2_dry] == [(ev, 2)]
    assert (
        state_file.read_text("utf-8"),
        briefs.list_briefs(div),
        handoffs.list_handoffs(div),
    ) == (before, [], [])


def test_garden_cli_escalate_writes_escalate_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    cfg = tmp_path / "cfg" / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text('[divisions.agent-practice]\nshort = "ap"\n', encoding="utf-8")
    paths.events_file().parent.mkdir(parents=True, exist_ok=True)
    row = json.dumps({"ts": time.time() - 60, "kind": "tick-spawn-failed"})
    _ = paths.events_file().write_text(row + "\n", encoding="utf-8")
    monkeypatch.setattr(garden, "default_repos", lambda _now: ())
    monkeypatch.setattr(garden_host, "scan_systemd_failed", lambda _run, **_k: [])
    monkeypatch.setenv("AGENT_OPS_NIGHTLY_REVIEW_DIR", str(tmp_path / "none"))

    parser = argparse.ArgumentParser()
    garden_cli.configure_parser(parser)
    dry_args = parser.parse_args(["--since", "2h", "--escalate", "ap", "--dry-run"])
    assert garden_cli.cmd_garden_args(dry_args) == 0
    digest = paths.state_dir() / "garden" / "escalate-agent-practice.md"
    latest = paths.state_dir() / "garden" / "latest.md"
    assert (digest.exists(), latest.exists()) == (False, False)

    live_args = parser.parse_args(["--since", "2h", "--escalate", "ap"])
    assert garden_cli.cmd_garden_args(live_args) == 0
    assert (digest.is_file(), latest.exists()) == (True, False)
    assert "tick-spawn-failed x1" in digest.read_text("utf-8")
    saved = json.loads(
        garden_escalate.escalate_path("agent-practice").read_text("utf-8")
    )
    assert "events: tick-spawn-failed" in saved["findings"]


def test_sprawl_intake_never_escalates_to_guardrail_work() -> None:
    div = "agent-practice"
    key = "a" * 64
    intake = (
        f"agent-practice-docs: Sprawl intake for {div}: [low priority] "
        f"Refactor Sprawl debt in agent-practice-docs (garden-sprawl-{key})"
    )
    for tick in range(5):
        assert garden_escalate.escalate(div, [intake], now=1000.0 + tick * 7200) == []
    assert briefs.list_briefs(div) == []
    assert handoffs.list_handoffs(div) == []


def test_nightly_review_never_escalates_to_guardrail_work() -> None:
    div = "agent-practice"
    line = (
        "knowledge-nightly-review (2026-12-18.md): VERDICT: CHECK - Review "
        "expanded cleanup authority."
    )
    for tick in range(5):
        assert garden_escalate.escalate(div, [line], now=1000.0 + tick * 7200) == []
    assert briefs.list_briefs(div) == []
    assert handoffs.list_handoffs(div) == []


def test_owner_question_never_escalates_to_guardrail_work() -> None:
    div = "agent-practice"
    line = "herdr: blocked leader ovr-practice (wWQ:pN) — owner question: Agent Ops install"
    for tick in range(5):
        assert garden_escalate.escalate(div, [line], now=1000.0 + tick * 7200) == []
    assert briefs.list_briefs(div) == []
    assert handoffs.list_handoffs(div) == []
