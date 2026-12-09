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

    def fake_collie(args: Sequence[str]) -> CommandResult:
        if list(args[:4]) == ["walky", "who", "--all", "--json"]:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "targets": [
                            {
                                "name": "ovr:pd",
                                "address": "collie-1/wPD:p1#abcd",
                                "space": {"key": "ovr:pd", "label": "ovr:pd"},
                            }
                        ]
                    }
                ),
                "",
            )
        sent_calls.append(list(args))
        return CommandResult(0, "sent", "")

    def fake_ops(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, "", "")

    first_batch, failed = handoffs_deliver.deliver_pending(
        now=1010.0, collie=fake_collie, ops_runner=fake_ops
    )
    assert failed == []
    assert [h.id for h in first_batch] == [queued.id]
    assert len(sent_calls) == 1
    assert "--outside" in sent_calls[0]
    assert sent_calls[0][2] == "collie-1/wPD:p1#abcd"
    assert handoffs_deliver.deliver_pending(
        now=1020.0, collie=fake_collie, ops_runner=fake_ops
    ) == ([], [])
    completed = handoffs.mark_done(queued.id, now=1030.0)
    assert completed is not None
    assert completed.done == 1030.0
    assert handoffs.list_handoffs() == []
