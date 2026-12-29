"""Scratch-only wake, hook and receiver replay. No host agent is launched."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, handoffs, hook, inbox_delivery, inbox_hooks, wake
from agent_ops import handoff_store as handoffs_store

if TYPE_CHECKING:
    from collections.abc import Callable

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


def _spend_budget(ident: str) -> None:
    """Offer until the retry budget fails the notice."""
    lease = inbox_delivery.Lease(seconds=1)
    for attempt in range(inbox_delivery.MAX_ATTEMPTS + 1):
        _ = inbox_delivery.offer(QUEUE, SID, now=2 + 2 * attempt, lease=lease)
    assert inbox_delivery.load(QUEUE).messages[ident].state == "failed"


def _handoff(ident: str) -> handoffs.Handoff:
    item = handoffs.find_handoff(ident)
    assert item is not None
    return item


def _race(*calls: Callable[[], object]) -> list[Exception]:
    barrier = threading.Barrier(len(calls))
    errors: list[Exception] = []

    def run(call: Callable[[], object]) -> None:
        _ = barrier.wait()
        try:
            _ = call()
        except inbox_delivery.LedgerError as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


@pytest.mark.usefixtures("receiver")
def test_bound_session_acks_failed_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    ident = _queue()
    _spend_budget(ident)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "different")
    assert cli.main(["handoff", "ack", ident], now=20) == 1
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "")
    assert cli.main(["handoff", "ack", ident], now=20) == 1
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("AGENT_OPS_DIVISION", "other")
    assert cli.main(["handoff", "ack", ident], now=20) == 1
    assert _handoff(ident).delivered is None
    monkeypatch.setenv("AGENT_OPS_DIVISION", QUEUE)
    assert cli.main(["handoff", "ack", ident], now=21) == 0
    assert _handoff(ident).delivered == 21
    assert inbox_delivery.load(QUEUE).messages[ident].state == "acknowledged"


@pytest.mark.usefixtures("receiver")
def test_successor_acks_failed_notice_and_predecessor_cannot() -> None:
    ident = _queue()
    _spend_budget(ident)
    _ = inbox_delivery.bind_session(QUEUE, "claude", "successor", enrolled=True)
    item = _handoff(ident)
    assert item.done is None
    with pytest.raises(inbox_delivery.LedgerError):
        _ = inbox_delivery.receive(item, SID, now=20)
    assert inbox_delivery.receive(item, "successor", now=21) is not None
    assert inbox_delivery.load(QUEUE).messages[ident].state == "acknowledged"


@pytest.mark.usefixtures("receiver")
def test_repeat_bind_closes_notice_left_open_by_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ident = _queue()

    def crash(_ident: str, **_: object) -> None:
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(handoffs_store, "mark_done", crash)
        with pytest.raises(OSError, match="interrupted"):
            _ = inbox_delivery.bind_session(QUEUE, "claude", "successor")
    assert _handoff(ident).done is None
    _ = inbox_delivery.bind_session(QUEUE, "claude", "successor")
    closed = _handoff(ident)
    assert closed.done is not None
    _ = inbox_delivery.bind_session(QUEUE, "claude", "successor")
    assert _handoff(ident) == closed


@pytest.mark.usefixtures("receiver")
def test_late_delivery_does_not_reopen_acknowledged_notice() -> None:
    ident = _queue()
    _spend_budget(ident)
    assert cli.main(["handoff", "ack", ident], now=20) == 0
    with pytest.raises(inbox_delivery.TransitionError):
        _ = inbox_delivery.accept(QUEUE, ident, now=21)
    with pytest.raises(inbox_delivery.TransitionError):
        _ = inbox_delivery.fail(QUEUE, ident, "late", now=21)
    assert inbox_delivery.offer(QUEUE, SID, now=400) is None
    assert cli.main(["handoff", "ack", ident], now=401) == 0
    assert _handoff(ident).delivered == 20
    assert inbox_delivery.load(QUEUE).messages[ident].state == "acknowledged"


@pytest.mark.parametrize("round_", range(5))
def test_retry_late_delivery_and_ack_race(receiver: Path, round_: int) -> None:
    ident = _queue(f"message {round_}")
    lease = inbox_delivery.Lease(seconds=1)
    for attempt in range(inbox_delivery.MAX_ATTEMPTS):
        _ = inbox_delivery.offer(QUEUE, SID, now=2 + 2 * attempt, lease=lease)
    item = _handoff(ident)
    errors = _race(
        lambda: inbox_delivery.offer(QUEUE, SID, now=100, lease=lease),
        lambda: inbox_delivery.accept(QUEUE, ident, now=100),
        lambda: inbox_delivery.receive(item, SID, now=100),
    )
    assert all(isinstance(e, inbox_delivery.TransitionError) for e in errors)
    final = inbox_delivery.load(QUEUE, receiver)
    assert final.messages[ident].state == "acknowledged"
    assert final.sessions[SID].lease == ""
    assert _handoff(ident).delivered == 100


@pytest.mark.parametrize("round_", range(5))
@pytest.mark.usefixtures("receiver")
def test_rebind_and_old_session_ack_race(round_: int) -> None:
    ident = _queue(f"message {round_}")
    _spend_budget(ident)
    item = _handoff(ident)
    errors = _race(
        lambda: inbox_delivery.bind_session(QUEUE, "claude", "successor"),
        lambda: inbox_delivery.receive(item, SID, now=100),
    )
    state = inbox_delivery.load(QUEUE).messages[ident].state
    assert state == ("failed" if errors else "acknowledged")
    assert (_handoff(ident).delivered is None) == bool(errors)
