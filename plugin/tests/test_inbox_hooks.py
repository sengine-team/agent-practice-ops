"""Scratch-only wake, hook and receiver replay. No host agent is launched."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from agent_ops import cli, handoffs, hook, inbox_delivery, inbox_hooks, wake

QUEUE = "example"
SID = "claude-receiver"


@pytest.fixture
def receiver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENT_OPS_DIVISION", QUEUE)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert cli.main(["handoff", "inbox-session", QUEUE]) == 0
    return handoffs.handoffs_dir().parent


def _queue(body: str = "private message") -> str:
    opts = wake.WakeOptions(pointer=True, now=1, sender="test-sender")
    result = wake.wake_agent("agent", body, division=QUEUE, opts=opts)
    assert result.outcome == "queued"
    return result.detail


def test_receiver_ack_only(receiver: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ident = _queue()
    assert ident == _queue()
    assert not wake.pointer_mark(QUEUE, receiver).exists()
    payload = {"session_id": SID, "cwd": str(receiver), "prompt": "example"}
    text = hook.handle("claude", "UserPromptSubmit", payload, environ={}, now=2)
    assert ident in text
    assert "test-sender" in text
    assert "private message" not in text
    assert "additionalContext" in text
    assert not inbox_hooks.reply(SID, "Stop", 3)
    assert inbox_delivery.load(QUEUE).messages[ident].state == "offered"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "different")
    assert cli.main(["handoff", "ack", ident], now=4) == 1
    item = handoffs.find_handoff(ident)
    assert item is not None
    assert item.delivered is None
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("AGENT_OPS_DIVISION", "other")
    assert cli.main(["handoff", "ack", ident], now=4) == 1
    monkeypatch.setenv("AGENT_OPS_DIVISION", QUEUE)
    assert cli.main(["handoff", "ack", ident], now=5) == 0
    assert inbox_delivery.load(QUEUE).messages[ident].state == "acknowledged"
    assert not inbox_hooks.reply(SID, "Stop", 400)


def test_block_once_and_retry(receiver: Path) -> None:
    ident = _queue()
    entry = Path(__file__).resolve().parents[1] / "hooks/common/hook.py"
    env = {
        "HOME": str(receiver),
        "PATH": str(receiver),
        "XDG_STATE_HOME": str(receiver.parent),
        "AGENT_RUNS_HOOK_HOST": "claude",
    }
    payload = json.dumps({"session_id": SID, "cwd": str(receiver)})
    cmd = [sys.executable, "-B", str(entry), "Stop"]

    def stop() -> str:
        return subprocess.check_output(
            cmd, cwd=receiver, env=env, input=payload, text=True
        )

    assert inbox_delivery.load(QUEUE).messages[ident].state == "queued"
    assert not inbox_hooks.reply("other", "Stop", 2)
    reply = json.loads(stop())
    assert reply["decision"] == "block"
    assert ident in reply["reason"]
    assert not stop()
    leased = inbox_delivery.load(QUEUE).messages[ident]
    assert leased.attempts == 1
    assert leased.lease_until is not None
    assert ident in inbox_hooks.reply(SID, "Stop", leased.lease_until + 1)
    assert inbox_delivery.load(QUEUE).messages[ident].attempts == 2
    assert cli.main(["handoff", "ack", ident]) == 0
    assert not stop()
    assert inbox_delivery.load(QUEUE).messages[ident].state == "acknowledged"


def test_disable_restores_pointer(receiver: Path) -> None:
    assert cli.main(["handoff", "inbox-session", QUEUE, "--disable"]) == 0
    _ = _queue()
    assert wake.pointer_mark(QUEUE, receiver).exists()
    assert not inbox_hooks.reply(SID, "Stop", 2)


@pytest.mark.parametrize("state", ["queued", "offered", "accepted"])
def test_rotation_fences_old_session(receiver: Path, state: str) -> None:
    old = _queue()
    if state != "queued":
        assert old in inbox_hooks.reply(SID, "Stop", 2)
    if state == "accepted":
        _ = inbox_delivery.accept(QUEUE, old, now=3)
    _ = inbox_delivery.bind_session(QUEUE, "claude", "replacement", enrolled=True)
    ledger = inbox_delivery.load(QUEUE, receiver)
    assert ledger.messages[old].detail == "session-generation-mismatch"
    assert ledger.messages[old].state == "failed"
    assert not ledger.sessions[SID].lease
    assert not inbox_hooks.reply(SID, "Stop", 4)
    assert not inbox_hooks.reply("replacement", "Stop", 5)
    new = _queue("fresh")
    assert inbox_delivery.offer(QUEUE, SID, now=6) is None
    assert new in inbox_hooks.reply("replacement", "Stop", 7)
