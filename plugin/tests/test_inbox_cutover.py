"""Oversee-only inbox cutover and interrupted ledger migration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Never
from unittest.mock import Mock

import pytest
from agent_ops import (
    cli,
    decision_queue,
    decision_routes,
    dispatch_wake,
    divisions,
    garden_host,
    handoffs,
    inbox_cutover,
    message_delivery,
    message_stale,
    wake,
)
from agent_ops.declare import parse_short
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


@pytest.fixture(autouse=True)
def _private_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _mode(mode: str) -> None:
    path = divisions.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(f'[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n')


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, "legacy"),
        ('mode = "observe"\n', "legacy"),
        ("[inbox_cutover", "invalid"),
        ('[inbox_cutover]\ndivision = "other"\nmode = "inbox"\n', "invalid"),
    ],
)
def test_absent_and_invalid_selectors(config: str | None, expected: str) -> None:
    if config is not None:
        path = divisions.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(config)
    assert inbox_cutover.mode() == expected
    assert inbox_cutover.fenced("oversee") == (expected == "invalid")
    assert not inbox_cutover.fenced("ovr-other")


@pytest.mark.parametrize("mode", ["hold", "inbox", "mistyped"])
def test_oversee_wakes_are_fenced(mode: str) -> None:
    _mode(mode)

    result = wake.wake_agent("oversee-1234", "automatic pointer")
    assert result.outcome == ("queued" if mode == "inbox" else "deferred")
    assert bool(handoffs.list_handoffs("oversee", inbox=True)) == (mode == "inbox")


def test_notify_error_stops_held_message_retry(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    notify = Mock(side_effect=OSError("pointer store unavailable"))
    retry = Mock()
    monkeypatch.setattr(message_delivery, "flush_pointers", notify)
    monkeypatch.setattr(message_stale, "deliver_held", retry)
    assert cli.main(["handoff", "deliver", "--division", "oversee"]) == 1
    assert "agent-ops: pointer store unavailable" in capsys.readouterr().err
    notify.assert_called_once_with("oversee")
    retry.assert_not_called()


def test_held_message_retry_oserror_is_reported(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    notify = Mock(return_value=[])
    retry = Mock(side_effect=OSError("receipt store unavailable"))
    monkeypatch.setattr(message_delivery, "flush_pointers", notify)
    monkeypatch.setattr(message_stale, "deliver_held", retry)
    assert cli.main(["handoff", "deliver", "--division", "oversee"]) == 1
    assert "agent-ops: receipt store unavailable" in capsys.readouterr().err
    notify.assert_called_once_with("oversee")
    retry.assert_called_once()


@pytest.mark.parametrize("after_destination_write", [False, True])
def test_restart_migration_preserves_legacy_receipts(
    monkeypatch: pytest.MonkeyPatch,
    after_destination_write: bool,
) -> None:
    pending = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", "Pending", "Body", run_length="8h"),
        receipt="pending",
    )
    prior = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", "Prior receipt", "Body"), receipt="prior"
    )
    receipt = handoffs.mark_done(prior.id, now=23)
    _mode("hold")
    original = divisions.write_json_list
    inbox = handoffs.division_file("oversee", inbox=True)

    def interrupted(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
        if path != inbox or after_destination_write:
            original(path, rows)
        if path == inbox:
            raise OSError("interrupted at destination")

    with monkeypatch.context() as patch:
        patch.setattr(divisions, "write_json_list", interrupted)
        assert cli.main(["handoff", "migrate-oversee", pending.id]) == 1

    assert handoffs.duplicate_ids() == set()
    shadow = handoffs.find_handoff(pending.id)
    assert shadow is not None
    assert shadow.inbox
    divisions.config_path().unlink()
    assert inbox_cutover.fenced("oversee")
    assert not inbox_cutover.fenced("ovr-other")
    _mode("hold")
    if after_destination_write:
        assert handoffs.read_handoffs(inbox) == [shadow]
    arrival = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", "New in hold", "Body")
    )
    assert not arrival.inbox
    assert cli.main(["handoff", "migrate-oversee", "--resume"]) == 0
    assert cli.main(["handoff", "migrate-oversee", pending.id]) == 0
    assert handoffs.find_handoff(prior.id) == receipt
    assert handoffs.find_handoff(arrival.id) == arrival
    _mode("inbox")
    retry = handoffs.add_handoff(pending, receipt=pending.id)
    assert retry.inbox
    assert retry.created == pending.created
    assert retry.run_length == "8h"
    assert retry.delivered is None
    assert retry.done is None


def test_decision_route_and_notification_respect_cutover() -> None:
    _mode("inbox")
    row = JsonObject(id="b-private", title="Review", source="brief")
    first = decision_routes.route(row, "oversee", "review", ("Title", "Body"), 12)
    second = decision_routes.route(row, "oversee", "review", ("Title", "Body"), 15)
    assert first.id == "h-b-private-review"
    assert first.inbox
    assert first == second

    def unexpected(_args: object) -> Never:
        pytest.fail("Decision notification reached the transport")

    decision_queue._notify(
        row,
        JsonObject(name="renamed-pilot", agent_status="idle"),
        unexpected,
    )
    assert "notified" in row
    assert len(handoffs.list_handoffs("oversee", inbox=True)) == 2


def test_garden_and_run_tick_hold_backlog_without_notifying(tmp_path: Path) -> None:
    _mode("hold")

    def unexpected(*_args: object) -> Never:
        pytest.fail("Scheduled Oversee wake reached a transport")

    assert not garden_host.notify_oversee("new digest", unexpected, wake=True)
    request = dispatch_wake.WakeRequest(
        tmp_path,
        parse_short("1h work", 10),
        tmp_path,
        10,
        0,
        (),
        0,
        ("needs-review",),
        None,
        True,
        False,
        herdr=unexpected,
        notify=unexpected,
    )
    assert dispatch_wake.evaluate_wake(request) == (True, False, "")
    assert not (tmp_path / dispatch_wake.WAKE_FILE).exists()


def test_chat_handoff_wakes_oversee_and_division_under_idle_and_fence_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from plugin.tests.test_message_pointer import DRAFT, Desk

    cfg = divisions.config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text('[divisions.sysadmin]\nshort = "sys"\n', encoding="utf-8")
    desk = Desk(tmp_path, monkeypatch)
    desk.set(name="oversee")
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-work")
    monkeypatch.setenv("AGENT_OPS_MODE", "investigate")
    assert cli.main(["handoff", "add", "oversee", "Blocked", "Worker cannot"]) == 1
    assert "worker sessions cannot run" in capsys.readouterr().err

    monkeypatch.setenv("AGENT_OPS_CHAT_SUBJECT", "oversee")
    assert cli.main(["handoff", "migrate-oversee", "--resume"]) == 1
    assert "owner chat sessions cannot run" in capsys.readouterr().err
    brief = ["brief", "add", "--division", "oversee", "--title", "T", "--summary", "S"]
    assert cli.main(brief) == 0
    assert "does not wake oversee" in capsys.readouterr().out
    assert cli.main(["handoff", "add", "oversee", "Order 1", "Restart desks"]) == 0
    assert "typed inbox pointer into oversee" in capsys.readouterr().out
    assert len(desk.prompts()) == 1
    assert "agent-ops handoff list --division oversee --inbox" in desk.prompts()[0][3]
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    _ = capsys.readouterr()
    assert len(desk.prompts()) == 1
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", "Background", "Stay quiet", inbox=True)
    )
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert "Pane notified: 0 pointer(s)." in capsys.readouterr().out
    assert len(desk.prompts()) == 1
    desk.set("working", name="oversee", screen=DRAFT)
    assert cli.main(["handoff", "add", "oversee", "Order 2", "Unlock work"]) == 0
    assert "inbox pointer held for oversee" in capsys.readouterr().out
    assert len(desk.prompts()) == 1
    desk.set("idle", name="oversee")
    from agent_ops import desk_handoffs

    real_prompt = desk_handoffs.prompt_agent
    monkeypatch.setattr(desk_handoffs, "prompt_agent", lambda *_a: "transient error")
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert "transient error" in capsys.readouterr().out
    assert len(desk.prompts()) == 1
    monkeypatch.setattr(desk_handoffs, "prompt_agent", real_prompt)
    assert cli.main(["handoff", "deliver", "--skip-messages"]) == 0
    assert "typed inbox pointer into oversee" in capsys.readouterr().out
    assert len(desk.prompts()) == 2
    desk.set(name="ovr-sys")
    assert cli.main(["handoff", "add", "sys", "Check mount", "Verify disk"]) == 0
    assert "typed inbox pointer into ovr-sys" in capsys.readouterr().out
    assert len(desk.prompts()) == 3
    desk.set(name="oversee")
    msg = ["message", "oversee", "--kind", "wake", "--subject", "Owner order from chat"]
    assert cli.main([*msg, "Route this now"]) == 0
    _ = capsys.readouterr()
    assert len(desk.prompts()) == 4
    for mode, extra in (("hold", []), ("inbox", ["--inbox"])):
        _mode(mode)
        desk.set(name="oversee")
        assert cli.main(["handoff", "add", "oversee", "Fenced", "Hold", *extra]) == 0
        assert "Pane notified: 0 pointer(s)." in capsys.readouterr().out
        assert len(desk.prompts()) == 4
