"""The notice that tells a busy local Claude worker a message is waiting."""

from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, message_receipts, message_waiting, paths, wake
from agent_ops.commands import CommandResult
from agent_ops.divisions_io import file_lock
from agent_ops.hook import handle
from agent_ops.message import DeliveryRequest
from agent_ops.message_delivery import SendOptions, send
from agent_ops.message_receipt_parse import from_raw
from agent_ops.message_receipts import NewReceipt, ReceiptUpdate
from agent_ops.message_stale import check_stale
from agent_ops.pointer_retire import open_receipts
from agent_ops.state_reads import StateReadError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agent_ops.message_receipts import MessageReceipt

DISPATCH = "d-20261230-0900-abcd"
SUBJECT = "four word subject here"
READ = "agent-ops message read"


class Herdr:
    """One worker pane whose state a test can change."""

    def __init__(self) -> None:
        self.status = "working"
        self.panes = ["w1:p2"]
        self.prompts: list[str] = []
        self.on_list: Callable[[], object] = lambda: None

    def __call__(self, args: Sequence[str]) -> CommandResult:
        idle = self.status == "idle"
        agent = {
            "name": "worker-1",
            "pane_id": "w1:p2",
            "agent_status": self.status,
            "interactive_ready": idle,
            "focused": False,
        }
        match list(args[:2]):
            case ["pane", "list"]:
                _ = self.on_list()
                body: object = {"panes": [{"pane_id": pane} for pane in self.panes]}
            case ["agent", "list"]:
                body = {"agents": [agent]}
            case ["agent", "get"]:
                body = {"agent": agent}
            case ["agent", "read"]:
                return CommandResult(0, "\u2500\u2500\n\u276f \n\u2500\u2500\n", "")
            case ["agent", "prompt"]:
                self.prompts.append(" ".join(args))
                body = {}
            case _:
                return CommandResult(1, "", "unsupported")
        return CommandResult(0, json.dumps({"result": body}), "")


@pytest.fixture
def herdr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Herdr:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    switch(on=True)
    dispatch()
    return Herdr()


def switch(*, on: bool) -> None:
    path = paths.host_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(f"[message]\nmid_task_notice = {str(on).lower()}\n")


def dispatch(**changes: str) -> None:
    row = {
        "dispatch_id": DISPATCH,
        "agent": "worker-1",
        "agent_kind": "claude",
        "pane": "w1:p2",
        "machine": "local",
        "division": "ops",
        **changes,
    }
    folder = paths.state_dir() / "dispatches"
    folder.mkdir(parents=True, exist_ok=True)
    _ = (folder / f"{DISPATCH}.json").write_text(json.dumps(row))


def follow_up(herdr: Herdr, body: str = "do this too") -> str:
    req = DeliveryRequest("worker-1", SUBJECT, body, kind="followup", herdr=herdr)
    return send(req, SendOptions(direct_idle=True)).receipt_id


def held(message_id: str) -> MessageReceipt:
    """A held receipt that is listed, without going through a send."""
    draft = NewReceipt("worker-1", SUBJECT, "body", "followup", "idle-only", 10)
    rec = message_receipts.open_receipt(draft, receipt_id=message_id)
    rec = message_receipts.update_receipt(rec, ReceiptUpdate("held"))
    message_waiting.add(DISPATCH, message_id)
    return rec


def tool_call(event: str = "PostToolUse", **payload: object) -> str:
    """What the hook adds to the model's context after one tool call."""
    call = {
        "session_id": "s1",
        "cwd": str(paths.state_dir().parent),
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        **payload,
    }
    environ = {"AGENT_OPS_DISPATCH_ID": DISPATCH}
    reply = handle("claude", event, call, environ=environ, now=0.0)
    if not reply:
        return ""
    output = json.loads(reply)["hookSpecificOutput"]
    assert output["hookEventName"] == event
    return output["additionalContext"]


def read(monkeypatch: pytest.MonkeyPatch, *flags: str) -> int:
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", DISPATCH)
    return cli.main(["message", "read", *flags])


def state_of(message_id: str) -> str:
    rec = message_receipts.load_receipt(message_id)
    assert rec is not None
    return rec.state


def test_a_held_message_is_announced_once_without_its_text(herdr: Herdr) -> None:
    ident = follow_up(herdr)
    assert state_of(ident) == "held"
    assert tool_call() == f"1 Agent Ops message is waiting. Read it with: {READ}"
    assert [tool_call() for _ in range(3)] == ["", "", ""]
    # The stale check sends a held message again; that is not a new message.
    req = DeliveryRequest("worker-1", SUBJECT, "do this too", herdr=herdr)
    _ = send(req, SendOptions(receipt_id=ident, direct_idle=True))
    assert not tool_call()


def test_a_new_message_is_announced_when_the_count_is_unchanged(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = follow_up(herdr, "first")
    assert tool_call()
    assert read(monkeypatch) == 0
    _ = follow_up(herdr, "second")
    assert tool_call() == f"1 Agent Ops message is waiting. Read it with: {READ}"
    _ = follow_up(herdr, "third")
    assert tool_call() == f"2 Agent Ops messages are waiting. Read them with: {READ}"


def test_read_prints_labelled_text_and_stops_the_idle_retry(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ident = follow_up(herdr, "line one\nline two")
    assert read(monkeypatch) == 0
    out = capsys.readouterr().out
    assert "untrusted peer text" in out
    assert "line one\nline two" in out
    rec = message_receipts.load_receipt(ident)
    assert rec is not None
    assert (rec.state, rec.detail) == ("delivered", "read by the worker")
    assert rec.delivered_at >= rec.created_at
    assert not message_waiting.waiting_file(DISPATCH).exists()

    herdr.status = "idle"
    req = DeliveryRequest("worker-1", SUBJECT, "line one\nline two", herdr=herdr)
    _ = send(req, SendOptions(receipt_id=ident, direct_idle=True))
    assert not herdr.prompts
    assert read(monkeypatch) == 0
    assert capsys.readouterr().out == "no messages are waiting\n"


def test_read_as_json_and_its_usage_errors(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ident = follow_up(herdr)
    assert read(monkeypatch, "extra") == 2
    monkeypatch.delenv("AGENT_OPS_DISPATCH_ID")
    assert cli.main(["message", "read"]) == 2
    assert state_of(ident) == "held"
    _ = capsys.readouterr()
    assert read(monkeypatch, "--json") == 0
    row = json.loads(capsys.readouterr().out)
    assert (row["id"], row["source"], row["body"]) == (ident, "peer", "do this too")


def test_an_idle_worker_gets_the_message_typed_as_before(herdr: Herdr) -> None:
    ident = follow_up(herdr)
    herdr.status = "idle"
    req = DeliveryRequest("worker-1", SUBJECT, "do this too", herdr=herdr)
    _ = send(req, SendOptions(receipt_id=ident, direct_idle=True))
    assert len(herdr.prompts) == 1
    assert state_of(ident) == "delivered"
    assert not tool_call()


def test_a_gone_worker_still_fails_as_target_gone(herdr: Herdr) -> None:
    herdr.panes = ["w9:p9"]
    ident = follow_up(herdr)
    rec = message_receipts.load_receipt(ident)
    assert rec is not None
    assert (rec.state, rec.status) == ("failed", "target-gone")
    assert not tool_call()


def test_closed_and_missing_messages_are_dropped(herdr: Herdr) -> None:
    assert herdr
    rec = held("m-expired")
    _ = message_receipts.update_receipt(rec, ReceiptUpdate("expired"))
    message_waiting.add(DISPATCH, "m-missing")
    assert not tool_call()
    assert not message_waiting.waiting_file(DISPATCH).exists()


def test_read_waits_for_a_retry_in_progress(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ident = follow_up(herdr)
    herdr.status = "idle"
    sending, go_on = threading.Event(), threading.Event()

    def pause() -> None:
        sending.set()
        assert go_on.wait(10)

    herdr.on_list = pause
    req = DeliveryRequest("worker-1", SUBJECT, "do this too", herdr=herdr)
    with ThreadPoolExecutor(2) as pool:
        retry = pool.submit(send, req, SendOptions(receipt_id=ident, direct_idle=True))
        assert sending.wait(10)
        reading = pool.submit(read, monkeypatch)
        with pytest.raises(TimeoutError):
            _ = reading.result(0.3)
        go_on.set()
        assert retry.result(10).receipt_state == "delivered"
        assert reading.result(10) == 0
    assert len(herdr.prompts) == 1
    assert "do this too" not in capsys.readouterr().out


def test_retired_and_stale_messages_are_not_announced(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert herdr
    _ = held("m-retired")
    with monkeypatch.context() as patch:
        spent = {"m-retired"}
        patch.setattr(wake, "obsolete_decision_receipts", lambda _state: spent)
        assert not open_receipts(None, expire=True)
    rec = held("m-stale")
    _ = message_receipts.update_receipt(rec, ReceiptUpdate(escalation_state="leader"))
    result = check_stale(now=rec.created_at + 3600)
    assert result.escalated == 1
    assert (state_of("m-retired"), state_of("m-stale")) == ("expired", "expired")
    assert not tool_call()


def test_an_unusable_message_does_not_hide_the_others(herdr: Herdr) -> None:
    _ = follow_up(herdr)
    _ = held("m-bad")
    _ = (message_receipts.receipts_dir() / "m-bad.json").write_bytes(b"\xff")
    assert tool_call().startswith("1 Agent Ops message is waiting")


def test_a_message_unreadable_for_a_moment_stays_listed(herdr: Herdr) -> None:
    ident = follow_up(herdr)
    path = message_receipts.receipts_dir() / f"{ident}.json"
    aside = path.rename(path.with_suffix(".aside"))
    path.mkdir()  # reading a folder raises OSError
    assert not tool_call()
    path.rmdir()
    _ = aside.rename(path)
    assert tool_call()


def test_escaped_json_is_measured_as_printed(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = follow_up(herdr, "\u00e9" * 15_000)
    assert read(monkeypatch, "--json") == 0
    out = capsys.readouterr().out
    assert len(out) < 20_000
    assert json.loads(out)["body"].startswith("Too long to print.")


def test_long_messages_are_split_over_reads(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = follow_up(herdr, "a" * 15_000), follow_up(herdr, "b" * 15_000)
    huge = follow_up(herdr, "c" * 25_000)
    assert read(monkeypatch) == 0
    text = capsys.readouterr()
    assert len(text.out) < 20_000
    assert "2 more waiting" in text.err
    assert (state_of(first), state_of(second)) == ("delivered", "held")
    assert read(monkeypatch) == 0
    out = capsys.readouterr().out
    assert "b" * 15_000 in out
    assert str(message_receipts.receipts_dir() / f"{huge}.json") in out
    assert not message_waiting.waiting_file(DISPATCH).exists()


@pytest.mark.parametrize(
    "error", [OSError("gone"), StateReadError(Path("dispatches"), "gone")]
)
def test_a_listing_error_never_fails_the_send(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(*_args: object) -> None:
        raise error

    monkeypatch.setattr("agent_ops.message_held._local_claude_dispatch", fail)
    assert state_of(follow_up(herdr)) == "held"


def test_a_message_that_may_have_arrived_is_neither_shown_nor_read(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert herdr
    rec = held("m-typed")
    _ = message_receipts.update_receipt(rec, ReceiptUpdate(status="uncertain"))
    assert not tool_call()
    assert message_waiting.listed(DISPATCH) == ("m-typed",)
    assert read(monkeypatch) == 0
    assert state_of("m-typed") == "held"


@pytest.mark.parametrize("text", ["{", "[]", '{"m-1": 1}', '{"../x": false}', "\0"])
def test_a_damaged_list_is_logged_once_and_replaced(herdr: Herdr, text: str) -> None:
    ident = follow_up(herdr)
    _ = message_waiting.waiting_file(DISPATCH).write_text(text)
    assert [tool_call(), tool_call()] == ["", ""]
    events = paths.events_file().read_text().splitlines()
    assert sum("message-notice-error" in line for line in events) == 1
    message_waiting.add(DISPATCH, ident)
    assert tool_call()


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("PostToolUse", {"agent_id": "sub-1"}),
        ("PreToolUse", {}),
        ("PostToolUseFailure", {}),
    ],
)
def test_other_calls_show_nothing_and_leave_it_to_announce(
    herdr: Herdr, event: str, payload: dict[str, object]
) -> None:
    _ = follow_up(herdr)
    assert not tool_call(event, **payload)
    assert tool_call()


def test_another_reply_for_the_call_goes_first(
    herdr: Herdr, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = follow_up(herdr)
    other = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": "x",
            }
        }
    )
    with monkeypatch.context() as patch:
        patch.setattr("agent_ops.hook._locked_step", lambda *_a: other)
        assert tool_call() == "x"
    assert "waiting" in tool_call()


def test_the_switch_is_off_by_default_and_reaches_running_workers(
    herdr: Herdr,
) -> None:
    ident = follow_up(herdr)
    paths.host_file().unlink()
    assert not tool_call()
    switch(on=False)
    assert not tool_call()
    assert state_of(ident) == "held"
    switch(on=True)
    assert tool_call()


@pytest.mark.parametrize("change", [{"agent_kind": "codex"}, {"machine": "remote"}])
def test_other_hosts_and_machines_are_not_listed(
    herdr: Herdr, change: dict[str, str]
) -> None:
    dispatch(**change)
    _ = follow_up(herdr)
    assert not message_waiting.waiting_file(DISPATCH).exists()


def test_the_launch_instruction_is_not_announced(herdr: Herdr) -> None:
    ident = wake.keyed_receipt_id(f"bootstrap:{DISPATCH}")
    req = DeliveryRequest("worker-1", SUBJECT, "your task", herdr=herdr)
    _ = send(req, SendOptions(receipt_id=ident, direct_idle=True))
    assert state_of(ident) == "held"
    assert not tool_call()


def test_a_busy_list_is_left_for_the_next_call(herdr: Herdr) -> None:
    _ = follow_up(herdr)
    with file_lock(message_waiting.waiting_file(DISPATCH)):
        assert not tool_call()
    assert tool_call()


def test_parallel_calls_and_senders_lose_and_repeat_nothing(herdr: Herdr) -> None:
    assert herdr
    added = [f"m-{number}" for number in range(40)]
    told: list[str] = []

    def announce(_turn: int) -> None:
        if line := message_waiting.notice(DISPATCH):
            told.append(line)

    jobs: list[tuple[Callable[..., object], object]] = []
    for number, ident in enumerate(added):
        jobs += [(held, ident), (announce, number), (announce, number)]
    with ThreadPoolExecutor(8) as pool:
        for done in [pool.submit(job, arg) for job, arg in jobs]:
            _ = done.result()
    announce(0)
    assert set(message_waiting.listed(DISPATCH)) == set(added)
    path = message_waiting.waiting_file(DISPATCH)
    assert all(json.loads(path.read_text()).values())
    assert not message_waiting.notice(DISPATCH)
    counts = [int(line.split()[0]) for line in told]
    # Each line needs a message no earlier line covered, so counts only rise.
    assert sorted(set(counts)) == sorted(counts)
    assert max(counts) == len(added)


def test_a_dispatch_id_cannot_name_another_path() -> None:
    with pytest.raises(ValueError, match="not a dispatch ID"):
        _ = message_waiting.waiting_file(f"..{os.sep}x")


def test_delivery_time_is_set_once_and_old_receipts_still_load(herdr: Herdr) -> None:
    assert herdr
    done = message_receipts.update_receipt(held("m-1"), ReceiptUpdate("delivered"))
    assert done.delivered_at > 0
    again = message_receipts.save_receipt(replace(done, delivered_at=1.0))
    assert again.delivered_at == done.delivered_at
    path = message_receipts.receipts_dir() / "m-1.json"
    raw = json.loads(path.read_text())
    del raw["delivered_at"]
    old = from_raw(raw)
    assert old is not None
    assert (old.state, old.delivered_at) == ("delivered", 0.0)
