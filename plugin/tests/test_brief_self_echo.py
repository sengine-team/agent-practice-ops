"""Own-division briefs stay out of that desk's inbox."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import briefs, cli, decision_queue, decision_records, divisions, handoffs

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def divs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    loaded = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(tmp_path)]}}
    )
    monkeypatch.setattr(divisions, "load_divisions", lambda *_a, **_k: loaded)


def _inbox_messages() -> list[str]:
    return [
        item.message for item in handoffs.list_handoffs("agent-practice", inbox=True)
    ]


def test_own_division_brief_does_not_echo_into_its_inbox(
    divs: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    del divs
    lead = {
        "AGENT_OPS_DIVISION": "agent-practice",
        "AGENT_RUNS_DIVISION": "agent-practice",
        "AGENT_RUNS_MODE": "route",
    }
    for key, value in lead.items():
        monkeypatch.setenv(key, value)
    add = ["brief", "add", "--division", "agent-practice", "--severity", "decision"]
    assert cli.main([*add, "--title", "Own lead decision", "--summary", "desk"]) == 0
    assert [b.title for b in briefs.list_briefs("agent-practice")] == [
        "Own lead decision"
    ]
    assert _inbox_messages() == []
    _ = decision_queue.tick(time.time())
    assert not any("Own lead decision" in msg for msg in _inbox_messages())
    rows = decision_records.list_decisions()
    assert any(row.get("title") == "Own lead decision" for row in rows)

    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-worker")
    worker = [*add, "--title", "Worker decision", "--summary", "from worker"]
    assert cli.main([*worker, "--run", "d-worker"]) == 0
    monkeypatch.delenv("AGENT_OPS_DISPATCH_ID")
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    monkeypatch.delenv("AGENT_RUNS_DIVISION")
    other = [*add, "--title", "Other sender", "--summary", "from other"]
    assert cli.main(other) == 0
    monkeypatch.setenv("AGENT_OPS_CHAT_SUBJECT", "owner")
    chat = [*add, "--title", "Chat decision", "--summary", "from chat"]
    assert cli.main(chat) == 0
    _ = decision_queue.tick(time.time() + 1)
    messages = _inbox_messages()
    assert any("Worker decision" in msg for msg in messages)
    assert any("Other sender" in msg for msg in messages)
    assert any("Chat decision" in msg for msg in messages)
    assert not any("Own lead decision" in msg for msg in messages)
