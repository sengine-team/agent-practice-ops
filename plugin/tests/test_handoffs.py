"""Tests for the deterministic division handoff queue and T0 delivery."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import handoffs, handoffs_deliver
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def test_handoff_queue_deliver_once_and_done(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    _ = (cfg_dir / "config.toml").write_text(
        '[divisions.pdomain]\nshort = "pd"\n', encoding="utf-8"
    )
    queued = handoffs.add_handoff(
        handoffs.HandoffInput(
            division="pd",
            title="Check mirror",
            message="Verify B2 mirror lag",
            repo="pdomain-data",
        ),
        now=1000.0,
    )
    assert queued.division == "pdomain"
    sent_calls: list[list[str]] = []

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        if cmd[:2] == ["agent", "list"]:
            payload = {
                "result": {"agents": [{"name": "ovr-pd", "agent_status": "idle"}]}
            }
            return CommandResult(0, json.dumps(payload), "")
        sent_calls.append(cmd)
        return CommandResult(0, "sent", "")

    def fake_ops(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, "", "")

    first_batch, failed = handoffs_deliver.deliver_pending(
        now=1010.0, herdr=fake_herdr, ops_runner=fake_ops
    )
    assert failed == []
    assert [h.id for h in first_batch] == [queued.id]
    assert len(sent_calls) == 1
    assert sent_calls[0][:3] == ["agent", "prompt", "ovr-pd"]
    assert sent_calls[0][3].startswith("Read ")
    assert sent_calls[0][3].endswith("wake-ovr-pd.md and follow it.")
    wake_body = (
        tmp_path / "state" / "agent-ops" / "prompts" / "wake-ovr-pd.md"
    ).read_text(encoding="utf-8")
    assert "ask_question" in wake_body
    assert "AskUserQuestion" in wake_body
    assert handoffs_deliver.deliver_pending(
        now=1020.0, herdr=fake_herdr, ops_runner=fake_ops
    ) == ([], [])
    completed = handoffs.mark_done(queued.id, now=1030.0)
    assert completed is not None
    assert completed.done == 1030.0
    assert handoffs.list_handoffs() == []


def test_handoff_deliver_defers_cleanly_when_working_or_blocked(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    queued = handoffs.add_handoff(
        handoffs.HandoffInput(division="ops", title="Triage", message="Check CI"),
        now=2000.0,
    )
    for status in ("working", "blocked"):

        def busy_herdr(args: Sequence[str], st: str = status) -> CommandResult:
            if list(args[:2]) == ["agent", "list"]:
                payload = {
                    "result": {"agents": [{"name": "ovr-ops", "agent_status": st}]}
                }
                return CommandResult(0, json.dumps(payload), "")
            return CommandResult(0, "", "")

        delivered, failed = handoffs_deliver.deliver_pending(
            now=2010.0, herdr=busy_herdr
        )
        assert delivered == []
        assert failed == []
        still_pending = handoffs.list_handoffs("ops")
        assert [h.id for h in still_pending] == [queued.id]
        assert still_pending[0].delivered is None

    def broken_herdr(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "down")

    delivered_err, failed_err = handoffs_deliver.deliver_pending(
        now=2020.0, herdr=broken_herdr
    )
    assert delivered_err == []
    assert failed_err == ["ops"]

    ops_calls: list[list[str]] = []
    herdr_calls: list[list[str]] = []

    def sleeping_herdr(args: Sequence[str]) -> CommandResult:
        herdr_calls.append(list(args))
        return CommandResult(0, json.dumps({"result": {"agents": []}}), "")

    def start_ops(args: Sequence[str]) -> CommandResult:
        ops_calls.append(list(args))
        return CommandResult(0, "started", "")

    started, failed_start = handoffs_deliver.deliver_pending(
        now=2030.0, herdr=sleeping_herdr, ops_runner=start_ops
    )
    assert failed_start == []
    assert [h.id for h in started] == [queued.id]
    assert ops_calls == [["oversee", "ops"]]
    assert herdr_calls == [["agent", "list"]]
