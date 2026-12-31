"""Regression tests: queued wakes type one short pointer into an idle, empty desk."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

import pytest
from agent_ops import (
    briefs,
    clean_wait,
    cli,
    cli_parallel,
    decision_records,
    desk_cli,
    desk_handoff,
    desk_hook,
    desk_notices,
    desk_sleep,
    desk_wake,
    dispatch_worktree,
    division_pause,
    division_ready_stall,
    divisions,
    handoffs,
    inbox_cutover,
    message,
    message_composer,
    message_delivery,
    message_focus_idle,
    message_pointer,
    message_receipts,
    message_screen,
    offload_return,
    offload_return_collect,
    oversee,
    paths,
    wake,
)
from agent_ops.commands import CommandResult, make_runner
from agent_ops.jsontypes import JsonObject
from agent_ops.rotate_policy import Leader

type Cap = pytest.CaptureFixture[str]
type MP = pytest.MonkeyPatch
EMPTY, DRAFT = "\u276f \n", "\u276f half-typed owner note\n"
SURVEY = (
    "● How is Claude doing this session? (optional)\n"
    "  1: Bad    2: Fine   3: Good   0: Dismiss\n"
    "\n"
    "──────────────────────────────────────────\n"
    "\u276f \n"
    "──────────────────────────────────────────\n"
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)


@pytest.mark.parametrize(
    ("screen", "draft"),
    [
        ("\u276f Auto mode: edits & safe commands auto-approved\n", False),
        ("\u276f (shift+tab to cycle)\n", False),
        (
            "\u276f Auto mode: edits & safe commands auto-approved\n"
            "(shift+tab to cycle)\n",
            False,
        ),
        ("\u276f \n⏵⏵ bypass permissions on (shift+tab to cycle)\n", False),
        (
            "│ \u276f \n"
            "│ ⏵⏵ auto mode: edits & safe commands auto-approved "
            "(shift+tab to cycle) · ← 2 agents │\n",
            False,
        ),
        (
            "\u276f check the restored desk\n"
            "⏵⏵ bypass permissions on (shift+tab to cycle)\n",
            True,
        ),
        (
            "\u276f explain why Auto mode: edits & safe commands auto-approved\n"
            "appears in the restored desk\n",
            True,
        ),
    ],
)
def test_agy_composer_placeholders_are_empty_but_real_drafts_hold(
    screen: str, draft: bool
) -> None:
    assert message_pointer.draft_in_composer(screen) is draft


class Desk:
    """A fake Herdr exposing one leader desk and recording every call."""

    def __init__(self, tmp_path: Path, mp: MP) -> None:
        self.root = tmp_path / "herdr"
        bindir = self.root / "bin"
        bindir.mkdir(parents=True)
        mp.setenv("FAKE_HERDR", str(self.root))
        from plugin.tests import fake_herdr

        fake_herdr.install(bindir, mp)
        self.set()

    def set(
        self,
        status: str = "idle",
        *,
        focused: bool = False,
        screen: str = EMPTY,
        name: str = "ovr-sys",
        ready: bool = True,
        **extra: object,
    ) -> None:
        d: dict[str, object] = {
            "name": name,
            "pane_id": "wTT:p1",
            "workspace_id": "wTT",
            "tab_id": "t1",
            "agent_status": status,
            "focused": focused,
            "screen": screen,
            "interactive_ready": ready and status in {"idle", "done"},
            **extra,
        }
        _ = (self.root / "desk.json").write_text(json.dumps(d), encoding="utf-8")

    def prompts(self) -> list[list[str]]:
        log = self.root / "calls.jsonl"
        lines = log.read_text().splitlines() if log.exists() else []
        return [c for ln in lines if (c := json.loads(ln))[:2] == ["agent", "prompt"]]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: MP) -> Desk:
    cfg = tmp_path / "config" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent))
    _ = (cfg / "config.toml").write_text('[divisions.sysadmin]\nshort = "sys"\n')
    return Desk(tmp_path, monkeypatch)


def _deliver(capsys: Cap, division: str = "sys", *, now: float | None = None) -> str:
    scope = ["--division", division] if division else []
    assert cli.main(["handoff", "deliver", "--skip-messages", *scope], now=now) == 0
    return capsys.readouterr().out


def _queue(title: str) -> None:
    _ = handoffs.add_handoff(handoffs.HandoffInput("sys", title, "Check the mount"))


def test_handoff_deliver_types_one_pointer_into_idle_empty_desk(
    desk: Desk, capsys: Cap
) -> None:
    _queue("Check the mount")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    [prompt] = desk.prompts()
    assert prompt[:3] == ["agent", "prompt", "ovr-sys"]
    assert "agent-ops handoff list --division sysadmin --inbox" in prompt[3]
    assert "\n" not in prompt[3]
    assert "Inbox newly queued: 0 notice(s)." in _deliver(capsys)
    assert len(desk.prompts()) == 1


@pytest.mark.parametrize("turn", ["none", "unsent", "working-unsent"])
def test_unconfirmed_pointer_stays_owed_and_is_sent_again(
    desk: Desk, capsys: Cap, monkeypatch: MP, turn: str
) -> None:
    _no_wait(monkeypatch)
    desk.set(turn=turn)
    _queue("Check the mount")
    out = _deliver(capsys)
    assert "Pane notified: 0 pointer(s)." in out
    assert "typed inbox pointer" not in out
    assert "no turn started" in out
    assert wake.pointer_mark("sysadmin").exists()
    (notice,) = handoffs.list_handoffs("sysadmin", inbox=True)
    watermark = wake.notified_mark("sysadmin")
    assert not watermark.exists() or notice.id not in watermark.read_text(
        encoding="utf-8"
    )
    desk.set(screen=DRAFT)
    assert "draft in the composer" in _deliver(capsys)
    assert len(desk.prompts()) == 1
    desk.set()
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    assert len(desk.prompts()) == 2


@pytest.mark.parametrize("turn", ["working", "finished", "history"])
def test_started_or_already_finished_turn_is_typed_once(
    desk: Desk, capsys: Cap, turn: str
) -> None:
    desk.set(turn=turn)
    _queue("Check the mount")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    _ = _deliver(capsys)
    assert len(desk.prompts()) == 1


@pytest.mark.parametrize(
    ("status", "focused", "screen", "name"),
    [
        ("working", False, EMPTY, "ovr-sys"),
        ("idle", True, EMPTY, "ovr-sys"),
        ("idle", False, DRAFT, "ovr-sys"),
        ("idle", False, "no composer on screen\n", "ovr-sys"),
        ("idle", False, SURVEY, "ovr-sys"),
        ("blocked", False, EMPTY, "ovr-sys"),
        ("working", False, EMPTY, "ao-cv-justfile-ff7f"),
    ],
)
def test_busy_or_drafting_agent_holds_the_pointer_until_it_is_idle(
    desk: Desk, capsys: Cap, status: str, focused: bool, screen: str, name: str
) -> None:
    desk.set(status, focused=focused, screen=screen, name=name)
    if name == "ovr-sys":
        _queue("Check the mount")
    else:
        assert wake.wake_agent(name, "Check the justfile").outcome == "queued"
    assert f"inbox pointer held for {name}" in _deliver(capsys, "")
    assert desk.prompts() == []
    desk.set(name=name)
    assert f"typed inbox pointer into {name}" in _deliver(capsys, "")
    assert len(desk.prompts()) == 1


def test_session_rating_survey_holds_without_sending_keys() -> None:
    calls: list[list[str]] = []

    def herdr(args: list[str]) -> CommandResult:
        calls.append(args)
        return CommandResult(0, SURVEY)

    agent = {"name": "ovr-sys", "agent_status": "idle"}
    hold = message_pointer.idle_hold("ovr-sys", agent, herdr)
    assert hold == "ovr-sys has the session-rating prompt open; held until it closes"
    assert calls == [["agent", "read", "ovr-sys", "--source", "visible"]]


def test_acknowledged_inbox_drops_the_pointer_without_typing(
    desk: Desk, capsys: Cap
) -> None:
    desk.set("working")
    _queue("Check the mount")
    _ = _deliver(capsys)
    for item in handoffs.list_handoffs("sysadmin", inbox=True):
        assert handoffs.acknowledge(item, now=5.0) is not None
    desk.set()
    assert "inbox pointer" not in _deliver(capsys)
    assert desk.prompts() == []


def test_ack_of_a_delivered_route_handoff_clears_its_notice(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    desk.set("working")
    inp = handoffs.HandoffInput("sys", "Inspect Herdr dialog", "Check the mount")
    route = handoffs.add_handoff(inp, receipt="h-b-20261213-2236-6208-route")
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sysadmin")
    assert cli.main(["handoff", "ack", route.id]) == 1
    assert "has not been delivered" in capsys.readouterr().err
    assert not paths.events_file().is_file()
    _ = _deliver(capsys)
    for _ in range(2):
        assert cli.main(["handoff", "ack", route.id]) == 0
        receipt = json.loads(capsys.readouterr().out)
        assert (receipt["id"], receipt["done"]) == (route.id, None)
    desk.set()
    assert "inbox pointer" not in _deliver(capsys)
    assert desk.prompts() == []


_DIVISION_DESKS = (
    ("image-services", "image-gen", "ovr-image-gen"),
    ("omarchy", "omarchy", "ovr-omarchy"),
    ("scans", "scans", "ovr-scans"),
    ("demo-child", "demo-kid", "ovr-demo-kid"),
    ("data-engine", "data-eng", "ovr-data-eng"),
)


@pytest.mark.parametrize(("division", "short", "desk_name"), _DIVISION_DESKS)
def test_division_rearm_skips_announced_unread_across_timer_passes(
    desk: Desk, capsys: Cap, division: str, short: str, desk_name: str
) -> None:
    _append_config(f'\n[divisions.{division}]\nshort = "{short}"\n')
    queue = f"agent:{division}"
    notice = handoffs.Handoff(queue, "T", "M", inbox=True, id="h-1", created=100)
    handoffs.write_handoffs(handoffs.division_file(queue, inbox=True), [notice])
    moment = notice.created + wake.STUCK_HANDOFF_SECONDS
    desk.set("done", name=desk_name)
    assert f"typed inbox pointer into {desk_name}" in _deliver(
        capsys, division, now=moment
    )
    watermark = wake.notified_mark(division)
    os.utime(watermark, (moment, moment))
    for interval in (1, 2):
        later = moment + interval * wake.STUCK_HANDOFF_SECONDS
        assert "Pane notified: 0 pointer(s)." in _deliver(capsys, division, now=later)
        assert not wake.pointer_mark(division).exists()
        if interval == 1:
            _ = watermark.rename(watermark.with_name(f"{queue}.notified"))
    assert len(desk.prompts()) == 1
    assert (unread := handoffs.find_handoff(notice.id)) is not None
    assert unread.delivered is None


def test_stale_pointer_drops_and_manual_wake_can_realert(
    desk: Desk, capsys: Cap
) -> None:
    queue = "sysadmin"
    args = [
        "message",
        "ovr-sys",
        "--kind",
        "wake",
        "--subject",
        "Check the sys inbox",
        "--body",
        "Inspect the mount.",
    ]
    assert cli.main(args) == 0
    _ = capsys.readouterr()
    (notice,) = handoffs.list_handoffs(queue, inbox=True)
    mark = wake.pointer_mark(queue)
    _ = mark.write_text("ovr-sys", encoding="utf-8")
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys)
    assert not mark.exists()

    desk.set(screen=DRAFT)
    assert cli.main(args) == 0
    _ = capsys.readouterr()
    assert len(desk.prompts()) == 1
    assert mark.exists()
    desk.set()
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    assert notice.id in desk.prompts()[-1][3]
    assert handoffs.list_handoffs(queue, inbox=True) == [notice]


@pytest.mark.parametrize("target", ["wTT:p1", "sys:ovr", "ovr-sys", "ovr:sys"])
def test_wake_and_owed_pointer_resolve_the_same_desk(
    desk: Desk, capsys: Cap, target: str
) -> None:
    args = ["message", target, "--kind", "wake", "--urgent", "--json", "--subject"]
    desk.set(screen=DRAFT)
    assert cli.main([*args, "check the sys inbox", "--body", "first"]) == 0
    held = json.loads(capsys.readouterr().out)
    assert (held["route"], held["status"]) == ("inbox", "queued")
    assert ("pointer held" in held["detail"], desk.prompts()) == (True, [])
    (notice,) = handoffs.list_handoffs("sysadmin", inbox=True)
    assert (notice.id, notice.priority) == (held["wake_id"], "urgent")
    assert handoffs.list_handoffs("agent:ovr-sys", inbox=True) == []
    assert wake.pointer_mark("sysadmin").exists()
    assert wake.queue_for("sys", "agent:sys") == "sysadmin"
    _ = (old := wake.pointer_mark("agent:sys")).write_text("sys")
    desk.set()
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys, "sys")
    assert ("sysadmin --inbox" in desk.prompts()[0][3], old.exists()) == (True, False)


def _append_config(text: str) -> None:
    with divisions.config_path().open("a", encoding="utf-8") as config:
        _ = config.write(text)


def _oversee_notice(title: str, *, after: str = "") -> handoffs.Handoff:
    item = handoffs.HandoffInput(
        "oversee", title, "Inbox body", inbox=True, after_handoff=after
    )
    return handoffs.add_handoff(item)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 1), ("true", 1), ("false", 0), ('"false"', 1)],
)
def test_oversee_pointer_defaults_on_and_honors_false(
    desk: Desk, capsys: Cap, value: str | None, expected: int
) -> None:
    if value is not None:
        _append_config(f"\n[oversee]\ninbox_pointer = {value}\n")
    desk.set(name="oversee")
    _ = _oversee_notice("Existing inbox item")
    out = _deliver(capsys, "oversee")
    assert "Inbox queued: 1 eligible unread notice(s)." in out
    assert f"Pane notified: {expected} pointer(s)." in out
    assert len(desk.prompts()) == expected


@pytest.mark.parametrize(
    ("status", "focused", "screen", "ready"),
    [
        ("working", False, EMPTY, True),
        ("idle", True, EMPTY, True),
        ("idle", False, DRAFT, True),
        ("idle", False, EMPTY, False),
    ],
)
def test_oversee_pointer_waits_for_the_shared_gate(
    desk: Desk, capsys: Cap, status: str, focused: bool, screen: str, ready: bool
) -> None:
    _append_config("\n[oversee]\ninbox_pointer = true\n")
    desk.set(status, name="oversee", focused=focused, screen=screen, ready=ready)
    first = _oversee_notice("First")
    _ = (_oversee_notice("Second"), _oversee_notice("Waiting", after="missing"))
    assert "Inbox queued: 0 eligible unread notice(s)." in _deliver(capsys, "sys")
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == []
    desk.set("done", name="oversee")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "oversee")
    [prompt] = desk.prompts()
    assert "2 unread inbox notice(s) for `oversee`" in prompt[3]
    assert "Inbox body" not in prompt[3]
    assert handoffs.acknowledge(first, now=5) is not None
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == [prompt]
    _ = _oversee_notice("New work")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "")
    assert len(desk.prompts()) == 2


def test_oversee_pointer_keeps_watermark_for_briefly_unready_item(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    from agent_ops import handoffs_orders

    _append_config("\n[oversee]\ninbox_pointer = true\n")
    desk.set(name="oversee")
    first = _oversee_notice("Announced first")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "oversee")
    held: set[str] = {first.id}
    ready = handoffs_orders.delivery_ready
    monkeypatch.setattr(
        handoffs_orders,
        "delivery_ready",
        lambda item, moment, obsolete: (
            item.id not in held and ready(item, moment, obsolete)
        ),
    )
    _ = _oversee_notice("Second while first is held")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "oversee")
    held.clear()
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert len(desk.prompts()) == 2


@pytest.mark.parametrize("mode", ["hold", "inbox", "invalid", "journal"])
def test_oversee_pointer_respects_cutover_fences(
    desk: Desk, capsys: Cap, mode: str
) -> None:
    _append_config("\n[oversee]\ninbox_pointer = true\n")
    desk.set(name="oversee")
    item = _oversee_notice("Existing inbox item")
    if mode == "journal":
        path = handoffs.handoffs_dir() / inbox_cutover.JOURNAL
        divisions.write_json_list(path, [{**item.to_dict(), "id": "migration-test"}])
    else:
        _append_config(f'\n[inbox_cutover]\ndivision = "oversee"\nmode = "{mode}"\n')
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    assert desk.prompts() == []


def _integration(
    did: str,
    outcome: dispatch_worktree.IntegrateOutcome,
    brief: str = "",
    detail: str = "",
) -> dispatch_worktree.IntegrateResult:
    return dispatch_worktree.IntegrateResult(
        did, outcome, f"dispatch/{did}", "/r", (), brief, detail, "sysadmin"
    )


def test_brief_add_and_tick_dispatches_wake_idle_lead(
    desk: Desk, monkeypatch: MP
) -> None:
    base = ["brief", "add", "--division", "sys", "--title", "ok", "--summary", "done"]
    assert cli.main([*base, "--severity", "info"]) == 0
    assert desk.prompts() == []
    assert cli.main([*base, "--severity", "info", "--run", "d-1"]) == 0
    assert "--division sysadmin --inbox" in desk.prompts()[0][3]
    for k, v in (("AGENT_OPS_CHAT_SUBJECT", "sys"), ("AGENT_OPS_DIVISION", "sysadmin")):
        monkeypatch.setenv(k, v)
        assert cli.main([*base, "--severity", "decision", "--run", "d-self"]) == 0
        monkeypatch.delenv(k)
    desk.set("working")
    assert cli.main([*base, "--severity", "blocker", "--run", "d-2"]) == 0
    assert len(desk.prompts()) == 1
    desk.set()
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 2
    woken: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desk_wake, "wake_division", lambda t, r, **_k: woken.append((t, r)) or "awake"
    )
    held_mh = _integration("d-h", "pending", "mh-1", "hold")
    pipe_hold = _integration(
        "d-p", "pending", "mh-p", "merge hold mh-p on d-p (pipeline:r:review)"
    )
    for item in (
        _integration("d-m", "merged"),
        held_mh,
        held_mh,
        pipe_hold,
        _integration("d-hb", "pending", "b-1", "open brief"),
        _integration("d-c", "conflict", "b-2", "x.py"),
        _integration("d-d", "deferred", "b-3", "dirty"),
    ):
        monkeypatch.setattr(cli_parallel, "integrate_completed", lambda i=item: [i])
        assert cli.main(["tick-dispatches"]) == 0
    # Only the lead-owned hold wakes: a merge needs no action.
    assert len(desk.prompts()) == 3
    assert len([w for w in woken if w[0] == "sysadmin"]) == 1


def test_pending_dispatch_dedupes_across_archive_and_notifies_state_transitions(
    desk: Desk, monkeypatch: MP
) -> None:
    inbox_path = handoffs.division_file("sysadmin", inbox=True)
    held_rcpt = _integration(
        "d-tr", "pending", "receipt-missing", "receipt-missing: missing receipt"
    )
    monkeypatch.setattr(cli_parallel, "integrate_completed", lambda: [held_rcpt])
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 1
    assert len(handoffs.list_handoffs("sysadmin", inbox=True)) == 1
    # Simulate lead closing and garden archiving the inbox notice.
    divisions.write_json_list(inbox_path, [])
    assert handoffs.list_handoffs("sysadmin", inbox=True) == []
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 1
    assert handoffs.list_handoffs("sysadmin", inbox=True) == []
    # A new hold emits once. The merge that ends it emits nothing.
    for next_res in (
        _integration("d-tr", "pending", "mh-1", "hold"),
        _integration("d-tr", "merged"),
    ):
        monkeypatch.setattr(cli_parallel, "integrate_completed", lambda r=next_res: [r])
        assert cli.main(["tick-dispatches"]) == 0
        divisions.write_json_list(inbox_path, [])
        assert cli.main(["tick-dispatches"]) == 0
        assert len(desk.prompts()) == 2


def _sys_notice(title: str, now: float) -> handoffs.Handoff:
    return handoffs.add_handoff(
        handoffs.HandoffInput("sysadmin", title, "body", inbox=True), now=now
    )


def test_consolidated_wake_pointer_lists_inline_notices_cap_and_older_count(
    desk: Desk, capsys: Cap
) -> None:
    desk.set("working")
    created = [_sys_notice(f"Notice {i:02d}", 100.0 + i) for i in range(1, 13)]
    _ = wake.pointer_mark("sysadmin").write_text("ovr-sys", encoding="utf-8")
    desk.set()
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    [first_prompt] = desk.prompts()
    text = first_prompt[3]
    assert "\n" not in text
    assert "12 unread inbox notice(s) for `sysadmin`" in text
    assert f"{created[-1].id}: Notice 12" in text
    assert "+2 more" in text
    assert "Notice 01" not in text
    # Two new notices arrive while the first 12 stay unacked.
    fresh_a = _sys_notice("Fresh A", 200.0)
    fresh_b = _sys_notice("Fresh B", 201.0)
    _ = wake.pointer_mark("sysadmin").write_text("ovr-sys", encoding="utf-8")
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    second_text = desk.prompts()[1][3]
    assert (
        "2 new unread inbox notice(s) for `sysadmin` (+12 older unread;" in second_text
    )
    assert f"{fresh_b.id}: Fresh B" in second_text
    assert f"{fresh_a.id}: Fresh A" in second_text
    assert "Notice 12" not in second_text
    command = second_text.partition("Run `")[2].partition("`")[0].split()
    assert command[0] == "agent-ops"
    assert cli.main([*command[1:], "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)["handoffs"]
    assert {row["id"] for row in shown} == {
        item.id for item in (*created, fresh_a, fresh_b)
    }


def test_handoff_list_new_filter_and_batch_ack(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    old1 = _sys_notice("Old 1", 10.0)
    old2 = _sys_notice("Old 2", 11.0)
    _ = wake.pointer_mark("sysadmin").write_text("ovr-sys", encoding="utf-8")
    _ = _deliver(capsys)
    new1 = _sys_notice("New 1", 20.0)
    new2 = _sys_notice("New 2", 21.0)
    _ = wake.pointer_mark("sysadmin").write_text("ovr-sys", encoding="utf-8")
    _ = _deliver(capsys)
    new3 = _sys_notice("New 3", 22.0)
    for flag in ("--new", "--since-last-wake"):
        assert cli.main(["handoff", "list", "--division", "sys", flag, "--json"]) == 0
        got = [h["id"] for h in json.loads(capsys.readouterr().out)["handoffs"]]
        assert got == [new3.id, new2.id, new1.id]
    assert cli.main(["handoff", "list", "--division", "sys", "--inbox", "--new"]) == 0
    assert "2 older unread" in capsys.readouterr().out
    # Non-owner and invalid argument combinations are rejected.
    monkeypatch.setenv("AGENT_OPS_DIVISION", "other")
    assert cli.main(["handoff", "ack", "--division", "sys", "--new"]) == 1
    _ = capsys.readouterr()
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sysadmin")
    assert cli.main(["handoff", "ack"]) == 2
    assert cli.main(["handoff", "ack", old1.id, "--new"]) == 2
    assert cli.main(["handoff", "ack", "--division", "sys", "--new", "--all"]) == 2
    monkeypatch.delenv("AGENT_OPS_DIVISION", raising=False)
    monkeypatch.delenv("AGENT_RUNS_DIVISION", raising=False)
    assert cli.main(["handoff", "ack", "--new"]) == 2
    monkeypatch.setenv("AGENT_OPS_DIVISION", "sysadmin")
    _ = capsys.readouterr()
    # Batch-ack --new clears only the new batch; multi-ID ack handles partial failure.
    assert cli.main(["handoff", "ack", "--division", "sys", "--new"]) == 0
    batch = json.loads(capsys.readouterr().out)
    assert batch["count"] == 3
    assert {r["id"] for r in batch["acknowledged"]} == {new1.id, new2.id, new3.id}
    assert cli.main(["handoff", "list", "--division", "sys", "--new", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["handoffs"] == []
    assert cli.main(["handoff", "ack", old1.id, "h-missing"]) == 1
    partial = json.loads(capsys.readouterr().out)
    assert (partial["count"], partial["acknowledged"][0]["id"]) == (1, old1.id)
    assert cli.main(["handoff", "ack", old2.id]) == 0
    _ = capsys.readouterr()
    assert handoffs.list_handoffs("sysadmin", inbox=True) == []
    # Legacy batch-0 .notified entries are excluded from --new while newer items show.
    legacy = _sys_notice("Legacy", 28.0)
    divisions.write_json_list(wake.notified_mark("sysadmin"), [{"id": legacy.id}])
    fresh = _sys_notice("After legacy", 29.0)
    assert cli.main(["handoff", "list", "--division", "sys", "--new", "--json"]) == 0
    assert [h["id"] for h in json.loads(capsys.readouterr().out)["handoffs"]] == [
        fresh.id
    ]
    # Batch-ack --all clears all unread notices in one call.
    assert cli.main(["handoff", "ack", "--division", "sys", "--all"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2
    assert handoffs.list_handoffs("sysadmin", inbox=True) == []
    # Generic wake wrapper titles extract concise single-line labels.
    bullet_item = handoffs.Handoff(
        id="h-1",
        division="sysadmin",
        title="Message for ovr-sys",
        message="New handoff queued:\n- h-9: **Mount disk** — full details",
        created=1.0,
        inbox=True,
    )
    assert wake.notice_label(bullet_item) == "h-9: Mount disk"


def test_direct_add_brief_oversee_and_offload_relay_wake_desks(
    desk: Desk, tmp_path: Path, monkeypatch: MP
) -> None:
    assert cli.main(["brief", "list", "--division", "sys"]) == 0
    _ = briefs.add_brief(briefs.BriefInput("sysadmin", "Plain", "No wake", "info"))
    assert desk.prompts() == []
    item = briefs.BriefInput("sysadmin", "Stale", "Escalated", "blocker")
    _ = briefs.add_brief(item, reuse_open=True)
    _ = briefs.add_brief(item, reuse_open=True)
    assert len(desk.prompts()) == 1
    assert "--division sysadmin --inbox" in desk.prompts()[0][3]

    _append_config("\n[oversee]\ninbox_pointer = true\n")
    desk.set(name="oversee")
    ovr = briefs.add_brief(briefs.BriefInput("oversee", "Corrupt", "Moved", "blocker"))
    assert any(
        ovr.id in h.message for h in handoffs.list_handoffs("oversee", inbox=True)
    )
    assert len(desk.prompts()) == 2
    assert desk.prompts()[1][2] == "oversee"

    desk.set(name="ovr-sys")
    rec = offload_return.RemoteDispatch(
        "d-offload",
        "sysadmin",
        str(tmp_path / "r"),
        "investigate",
        "laptop",
        "lx",
        "/w",
        created_at=1.0,
    )
    offload_return.remember(rec)
    rows = [
        {
            "id": "b-20261215-1300-abcd",
            "division": "sysadmin",
            "title": "Investigation done",
            "summary": "Found root cause",
            "severity": "info",
            "created": 2.0,
            "repo": "r",
            "run_id": "d-offload",
            "resolved": None,
        }
    ]
    monkeypatch.setattr(cli_parallel, "integrate_completed", list)
    monkeypatch.setattr(
        offload_return_collect,
        "make_runner",
        lambda *_a, **_k: lambda _argv: CommandResult(0, json.dumps(rows)),
    )
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 3
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 3

    clean_wait.report_expired(
        divisions.state_path(),
        {"p1": "closed"},
        {"p1": ("24h", "sysadmin")},
        dry_run=False,
    )
    assert len(desk.prompts()) == 3
    req = message.DeliveryRequest("w1", "Subj", "Body")
    _ = message_composer.target_gone(
        req, JsonObject(division="sysadmin"), "d-gone", None
    )
    assert len(desk.prompts()) == 4


def test_focused_empty_composer_delivers_after_60s_stability(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(message_focus_idle.time, "time", lambda: clock[0])
    desk.set(focused=True, state_change_seq=5, revision=1)
    _queue("Check the mount")
    assert "is focused; held until the composer is idle" in _deliver(capsys)
    assert desk.prompts() == []
    clock[0] = 1059.0
    assert "is focused; held until the composer is idle" in _deliver(capsys)
    assert desk.prompts() == []
    clock[0] = 1060.0
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    assert len(desk.prompts()) == 1
    assert not wake.pointer_mark("sysadmin").with_suffix(".focus-idle").exists()


def test_focused_draft_or_activity_resets_idle_window(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    clock = [2000.0]
    monkeypatch.setattr(message_focus_idle.time, "time", lambda: clock[0])
    desk.set(focused=True, state_change_seq=10)
    _queue("Check the mount")
    assert "inbox pointer held for ovr-sys" in _deliver(capsys)
    clock[0] = 2050.0
    desk.set(focused=True, screen=DRAFT, state_change_seq=10)
    assert "has a draft in the composer" in _deliver(capsys)
    clock[0] = 2065.0
    desk.set(focused=True, screen=EMPTY, state_change_seq=10)
    assert "is focused; held until the composer is idle" in _deliver(capsys)
    clock[0] = 2124.0
    assert "is focused; held until the composer is idle" in _deliver(capsys)
    clock[0] = 2130.0
    desk.set(focused=True, screen="output\n\u276f \n", state_change_seq=11)
    assert "is focused; held until the composer is idle" in _deliver(capsys)
    clock[0] = 2190.0
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    assert len(desk.prompts()) == 1


@pytest.mark.parametrize(
    ("extra", "screen", "delivered"),
    [
        ({"last_input_unix_ms": 940_000}, EMPTY, True),
        ({"last_input_unix_ms": 941_000}, EMPTY, False),
        ({"last_input_unix_ms": 0}, EMPTY, False),
        ({"last_input_unix_ms": 940_000}, DRAFT, False),
        ({"last_input_unix": 940}, EMPTY, True),
        ({"input_idle_seconds": 60.0}, EMPTY, True),
        ({"input_idle_seconds": 59.0}, EMPTY, False),
        ({"input_idle_seconds": -5.0}, EMPTY, False),
    ],
)
def test_focused_herdr_input_timestamp_gates_immediate_delivery(
    desk: Desk,
    capsys: Cap,
    monkeypatch: MP,
    extra: dict[str, object],
    screen: str,
    delivered: bool,
) -> None:
    monkeypatch.setattr(message_focus_idle.time, "time", lambda: 1000.0)
    desk.set(focused=True, screen=screen, **extra)
    _queue("Check the mount")
    out = _deliver(capsys)
    if delivered:
        assert "typed inbox pointer into ovr-sys" in out
        assert len(desk.prompts()) == 1
    else:
        assert "inbox pointer held for ovr-sys" in out
        assert desk.prompts() == []


def test_oversee_focused_idle_delivers_after_60s(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _append_config("\n[oversee]\ninbox_pointer = true\n")
    clock = [3000.0]
    monkeypatch.setattr(message_focus_idle.time, "time", lambda: clock[0])
    desk.set("idle", name="oversee", focused=True, screen=EMPTY, ready=True)
    _ = _oversee_notice("Queued notice")
    assert "Pane notified: 0 pointer(s)." in _deliver(capsys, "oversee")
    clock[0] = 3060.0
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "oversee")
    assert len(desk.prompts()) == 1


def test_conflict_blocker_wakes_idle_lead_once(
    desk: Desk, monkeypatch: MP, capsys: Cap
) -> None:
    assert cli.main(["brief", "list", "--division", "sys"]) == 0
    _ = capsys.readouterr()
    b = briefs.add_brief(
        briefs.BriefInput("sysadmin", "Conflict", "app.py", "blocker", run_id="d-1")
    )
    assert len(desk.prompts()) == 1
    mk = dispatch_worktree.IntegrateResult
    res = mk("d-1", "conflict", "d/1", "/r", ("a.py",), b.id, "a.py", "sysadmin")
    monkeypatch.setattr(cli_parallel, "integrate_completed", lambda: [res])
    assert cli.main(["tick-dispatches"]) == 0
    assert len(desk.prompts()) == 1


def test_decisions_tick_wakes_silent_brief_unblocks_review_note_and_pushes_oversee(
    desk: Desk, capsys: Cap
) -> None:
    desk_hook.clear()
    desk.set(name="oversee")
    bi = briefs.BriefInput
    first = briefs.add_brief(
        bi("sysadmin", "First", "Choice 1\nescalate: oversee"), now=10
    )
    second = briefs.add_brief(
        bi("sysadmin", "Second", "Choice 2\nescalate: oversee"), now=11
    )
    assert handoffs.list_handoffs("sysadmin", inbox=True) == []
    assert cli.main(["decisions", "tick"], now=100) == 0
    assert [h for h in handoffs.list_handoffs("sysadmin") if not h.inbox] == []
    assert len(handoffs.list_handoffs("sysadmin", inbox=True)) == 2
    assert wake.pointer_mark("sysadmin").exists()
    assert [p[2] for p in desk.prompts()] == ["oversee"]
    prov = JsonObject(
        basis="owner-choice", **dict.fromkeys(decision_records.PROVENANCE_FIELDS, "ok")
    )
    assert decision_records.qualify(first.id, prov)
    assert cli.main(["decisions", "tick"], now=101) == 0
    notes = {r["id"]: r.get("notified") for r in decision_records.list_decisions()}
    assert notes[first.id] == f"decision:{first.id}:active"
    assert notes[second.id] == f"decision:{second.id}:review"
    assert len(desk.prompts()) == 2
    assert cli.main(["brief", "resolve", first.id]) == 1
    assert "owned by decisions" in capsys.readouterr().err
    third = briefs.add_brief(
        bi("sysadmin", "Third", "Choice 3\nescalate: oversee"), now=102
    )
    assert cli.main(["decisions", "tick"], now=103) == 0
    notes = {r["id"]: r.get("notified") for r in decision_records.list_decisions()}
    assert notes[third.id] is None
    assert len(desk.prompts()) == 2
    [review] = [
        h
        for h in handoffs.list_handoffs("oversee", inbox=True)
        if h.message.startswith("Run `agent-ops decisions scan`")
    ]
    assert handoffs.acknowledge(review, now=104) is not None
    assert cli.main(["decisions", "tick"], now=105) == 0
    notes = {r["id"]: r.get("notified") for r in decision_records.list_decisions()}
    assert notes[third.id] == f"decision:{third.id}:review"
    assert len(handoffs.list_handoffs("sysadmin", inbox=True)) == 3
    assert cli.main(["brief", "resolve", third.id]) == 0


def test_rotate_nudge_route_reuse_and_snapshot_inbox(
    desk: Desk, tmp_path: Path, capsys: Cap
) -> None:
    from agent_ops import prompt_snapshot, rotate, rotate_policy, route_spawn

    sys_div = divisions.load_divisions()["sysadmin"]
    ldr = rotate_policy.Leader(
        "sysadmin",
        sys_div,
        "sys:ovr",
        "wTT",
        "idle",
        "1",
        "claude",
        "ovr-sys",
        "wTT:p1",
    )
    assert rotate.ask_for_note(ldr, "Note", "rotation-nudge").outcome == "queued"
    assert wake.pointer_mark("sysadmin").exists()
    ovr = rotate_policy.Leader(
        None, None, "oversee", "wOV", "idle", "1", "claude", "oversee", "wOV:p1"
    )
    assert rotate.ask_for_note(ovr, "Note", "rotation-nudge").outcome == "queued"
    assert "typed inbox pointer into ovr-sys" in _deliver(capsys)
    desk.set(name="oversee")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, "oversee")

    repo = tmp_path / "sys-repo"
    repo.mkdir()
    _append_config(f'\nrepos = ["{repo}"]\n')
    ws = [{"workspace_id": "wTT", "label": "sys:ovr"}]
    ag = [{"name": "ovr-sys", "workspace_id": "wTT", "pane_id": "wTT:p1"}]
    reply = json.dumps({"result": {"workspaces": ws, "agents": ag}})
    spec = route_spawn.RouteSpec("r-20261215-1800-aaaa", "Reuse", "G", repo, "claude")
    res = route_spawn.spawn_route(lambda _a: CommandResult(0, reply, ""), spec)
    assert (res.reused, res.prompt_error, wake.pointer_mark("sysadmin").exists()) == (
        True,
        "",
        True,
    )
    snap = prompt_snapshot.render_oversee_prompt
    assert "Message for ovr-sys" in snap("ovr-sys", "Base", division_name="sysadmin")
    assert "Message for oversee" in snap("oversee", "Base", division_name="")
    from agent_ops import division_status_cli
    from agent_ops.division_status_cache import DisplayCache

    root = divisions.state_path()
    collected = division_status_cli.collect_handoffs(root, DisplayCache(root))
    assert any("[inbox]" in line for line in collected.get("sysadmin", ()))
    q = handoffs.add_handoff(handoffs.HandoffInput("sysadmin", "Q", "Body"), now=4.0)
    queue, body = "agent:ovr-sys", f"- {q.id}: Q"
    mirror = handoffs.Handoff(queue, "Mirror", body, id="h-m", created=4.5, inbox=True)
    handoffs.write_handoffs(handoffs.division_file(queue, inbox=True), [mirror])
    snap_sys = snap("ovr-sys", "Base", division_name="sysadmin")
    assert (q.id in snap_sys, "Mirror" not in snap_sys) == (True, True)
    for item in handoffs.list_handoffs("oversee", inbox=True):
        assert handoffs.acknowledge(item, now=5.0) is not None
    assert "Message for oversee" not in snap("oversee", "Base", division_name="")


def test_tick_service_runs_handoff_deliver_without_skip_messages() -> None:
    from pathlib import Path

    unit = Path(__file__).parents[1] / "systemd" / "agent-ops-tick.service"
    text = unit.read_text(encoding="utf-8")
    assert "agent-ops tick-runner" in text
    assert "--skip-messages" not in text


def test_bootstrap_sender_preserves_terminal_receipt_states(tmp_path: Path) -> None:
    from agent_ops import message_receipt_parse, message_receipts

    opts = wake.WakeOptions(
        key="bootstrap:d-20261215-1800-t", now=100.0, state_dir=tmp_path
    )
    assert message_receipt_parse.send_worker("w-t", "S", "B", opts).outcome == "queued"
    (rcpt,) = message_receipts.list_receipts(root=tmp_path)
    upd = message_receipts.ReceiptUpdate
    rcpt = message_receipts.update_receipt(
        rcpt, upd(state="delivered", detail="typed"), root=tmp_path
    )
    again = message_receipt_parse.send_worker("w-t", "S", "B", opts)
    assert (again.outcome, again.status, again.detail) == (
        "queued",
        "delivered",
        rcpt.id,
    )
    loaded = message_receipts.load_receipt(rcpt.id, root=tmp_path)
    assert loaded is not None
    assert loaded.detail == "typed"
    exp_opts = wake.WakeOptions(
        key="bootstrap:d-20261215-1800-e", now=100.0, state_dir=tmp_path
    )
    exp_res = message_receipt_parse.send_worker("w-t", "S", "B", exp_opts)
    exp_rec = message_receipts.load_receipt(exp_res.detail, root=tmp_path)
    assert exp_rec is not None
    _ = message_receipts.update_receipt(
        exp_rec, upd(state="expired", detail="timed out"), root=tmp_path
    )
    after = message_receipt_parse.send_worker("w-t", "S", "B", exp_opts)
    assert (after.outcome, after.status, after.detail) == (
        "failed",
        "expired",
        "timed out",
    )
    bad = wake.WakeOptions(herdr=lambda _a: "not-a-result", state_dir=tmp_path)
    with pytest.raises(TypeError, match="CommandResult"):
        message_receipt_parse.send_worker("w-t", "S", "B", bad)


def test_handoff_priority_orders_cli_and_wake_pointer(desk: Desk, capsys: Cap) -> None:
    priorities = [
        ("Low", ["--priority", "low"]),
        ("Normal", []),
        ("High", ["--priority", "high"]),
        ("Urgent", ["--urgent"]),
    ]
    for title, flags in priorities:
        assert cli.main(["handoff", "add", "sys", title, "Body", *flags]) == 0
        out = capsys.readouterr().out
        assert (f"[{title.upper()}]" in out) == bool(flags)
    with pytest.raises(SystemExit) as exc:
        _ = cli.main(
            ["handoff", "add", "sys", "Bad", "Body", "--urgent", "--priority", "low"]
        )
    assert exc.value.code == 2

    args = ["handoff", "list", "--division", "sys"]
    assert cli.main([*args, "--json"]) == 0
    ordered = json.loads(capsys.readouterr().out)["handoffs"]
    assert [(row["title"], row["priority"]) for row in ordered] == [
        (title, title.lower()) for title, _ in reversed(priorities)
    ]
    assert cli.main(args) == 0
    lines = capsys.readouterr().out.splitlines()
    for line, (title, flags) in zip(lines[:4], reversed(priorities), strict=True):
        state = f"{title.upper()} | " if flags else ""
        assert f"[sysadmin | {state}queued] {title}" in line
    assert cli.main([*args, "--urgent", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["handoffs"] == ordered[:1]

    delivery = _deliver(capsys)
    assert [delivery.index(title) for title, _ in reversed(priorities)] == sorted(
        delivery.index(title) for title, _ in priorities
    )
    assert "[URGENT] -> sysadmin: Urgent" in delivery
    [[_, _, _, prompt]] = desk.prompts()
    assert "Agent Ops: [URGENT] 4 unread inbox notice(s) for `sysadmin`" in prompt
    assert (
        prompt.index("[URGENT] Urgent")
        < prompt.index("[HIGH] High")
        < prompt.index("Normal")
    )
    assert "[URGENT] [URGENT]" not in prompt
    assert cli.main(["handoff", "done", ordered[0]["id"]]) == 0
    assert [
        item.priority for item in handoffs.list_handoffs("sysadmin", inbox=True)
    ] == ["high", None, "low"]


def test_flush_pointers_delivers_urgent_queue_before_normal_queue(
    monkeypatch: MP,
) -> None:
    _no_wait(monkeypatch)
    _ = handoffs.add_handoff(
        handoffs.HandoffInput(
            "alpha", "Normal work", "m", inbox=True, priority="normal"
        ),
        now=1.0,
    )
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("zeta", "Urgent fix", "m", inbox=True, priority="urgent"),
        now=2.0,
    )
    _ = wake.pointer_mark("alpha").write_text("ovr-alpha", encoding="utf-8")
    _ = wake.pointer_mark("zeta").write_text("ovr-zeta", encoding="utf-8")
    prompted: list[tuple[str, str]] = []
    agents = [
        {
            "name": "ovr-alpha",
            "pane_id": "w1:p1",
            "agent_status": "idle",
            "interactive_ready": True,
            "focused": False,
        },
        {
            "name": "ovr-zeta",
            "pane_id": "w1:p2",
            "agent_status": "idle",
            "interactive_ready": True,
            "focused": False,
        },
    ]

    def fake_herdr(argv: list[str]) -> CommandResult:
        if argv[:2] == ["agent", "list"]:
            return CommandResult(0, json.dumps({"result": {"agents": agents}}))
        if argv[:2] == ["agent", "get"]:
            hit = next(a for a in agents if a["name"] == argv[2])
            return CommandResult(0, json.dumps({"result": {"agent": hit}}))
        if argv[:2] == ["agent", "read"]:
            return CommandResult(0, EMPTY)
        if argv[:2] == ["agent", "prompt"]:
            prompted.append((argv[2], argv[3]))
            return CommandResult(0, "{}")
        return CommandResult(1, "")

    results = message_delivery.flush_pointers(herdr=fake_herdr)
    assert [r.queue for r in results] == ["zeta", "alpha"]
    assert [name for name, _ in prompted] == ["ovr-zeta", "ovr-alpha"]
    assert "[URGENT]" in prompted[0][1]
    assert "[URGENT]" not in prompted[1][1]


def _no_wait(monkeypatch: MP) -> None:
    monkeypatch.setattr(message_screen, "WAIT_SECONDS", 0.0)


def test_draft_typed_before_the_send_is_not_submitted(desk: Desk, capsys: Cap) -> None:
    desk.set(screens=[EMPTY, DRAFT])
    _queue("Check the mount")
    assert "draft in the composer" in _deliver(capsys)
    assert desk.prompts() == []
    assert wake.pointer_mark("sysadmin").exists()


def _typed_text(desk: Desk) -> str:
    return f"\u276f {desk.prompts()[-1][3]}\nlong reply\n\u276f \n"


def test_late_turn_in_recent_history_is_recorded_once(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set(turn="none", agent_session="one")
    _queue("Check the mount")
    assert "no turn started" in _deliver(capsys)
    desk.set(agent_session="one", recent=_typed_text(desk))
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    assert len(desk.prompts()) == 1
    assert not wake.pointer_mark("sysadmin").exists()
    (notice,) = handoffs.list_handoffs("sysadmin", inbox=True)
    assert notice.id in wake.notified_mark("sysadmin").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "later",
    [
        {"completion_seq": 9},
        {"state_change_seq": 9},
        {"agent_session": "two", "state_change_seq": 1},
    ],
    ids=["unrelated-turn", "unknown-and-back", "restarted-agent"],
)
def test_later_sequence_change_is_not_delivery(
    desk: Desk, capsys: Cap, monkeypatch: MP, later: dict[str, object]
) -> None:
    _no_wait(monkeypatch)
    before: dict[str, object] = {"agent_session": "one", "state_change_seq": 4}
    desk.set(turn="none", **before)
    _queue("Check the mount")
    _ = _deliver(capsys)
    desk.set(turn="none", **(before | later))
    assert "no turn started" in _deliver(capsys)
    assert len(desk.prompts()) == 2


def test_history_from_another_session_is_not_delivery(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set(turn="none", agent_session="one")
    _queue("Check the mount")
    _ = _deliver(capsys)
    desk.set(turn="none", agent_session="two", recent=_typed_text(desk))
    assert "no turn started" in _deliver(capsys)
    assert len(desk.prompts()) == 2


@pytest.mark.parametrize("change", ["new-mail", "new-session"])
def test_cap_resets_for_new_mail_or_a_new_session(
    desk: Desk, capsys: Cap, monkeypatch: MP, change: str
) -> None:
    _no_wait(monkeypatch)
    desk.set(turn="none", agent_session="one")
    _queue("Check the mount")
    for _ in range(5):
        _ = _deliver(capsys)
    assert len(desk.prompts()) == 3
    if change == "new-mail":
        _queue("Second notice")
    else:
        desk.set(turn="none", agent_session="two")
    _ = _deliver(capsys)
    assert len(desk.prompts()) == 4


def test_pass_stops_waiting_once_its_budget_is_spent(
    tmp_path: Path, monkeypatch: MP
) -> None:
    monkeypatch.setattr(message_screen, "WAIT_SECONDS", 0.05)
    sent: list[str] = []
    agent = {"name": "d", "agent_status": "idle", "interactive_ready": True}
    marks = {q: tmp_path / f"{q}.pointer" for q in ("a", "b")}
    for mark in marks.values():
        _ = mark.write_text("d", encoding="utf-8")

    def herdr(_args: list[str]) -> CommandResult:
        return CommandResult(0, EMPTY)

    def prompt(_herdr: object, _name: str, body: str) -> str:
        sent.append(body)
        return ""

    desks = message_pointer.Desks(
        owed=lambda: {"a": "d", "b": "d"},
        unread=lambda q: ((f"h-{q}",), q),
        mark=marks.__getitem__,
        resolve=lambda _n, h: (agent, h, ""),
        prompt=prompt,
        herdr=herdr,
        record=lambda _q, _ids: None,
        forget=lambda _q, _ids: None,
        deadline=time.monotonic() + 0.02,
    )
    first, second = message_pointer.flush(desks)
    assert len(sent) == 1
    assert "no turn started" in first.detail
    assert "wait budget" in second.detail
    assert marks["b"].exists()


def test_desks_not_yet_tried_go_first_in_the_next_pass(desk: Desk) -> None:
    for queue in ("tried-first", "tried-later", "untried"):
        _ = wake.pointer_mark(queue).write_text(queue, encoding="utf-8")
    for queue, moment in (("tried-later", 200.0), ("tried-first", 100.0)):
        state = wake.pointer_mark(queue).with_suffix(".typing")
        _ = state.write_text("{}", encoding="utf-8")
        os.utime(state, (moment, moment))
    queues = ["tried-later", "tried-first", "untried"]
    assert sorted(queues, key=wake.pass_order) == [
        "untried",
        "tried-first",
        "tried-later",
    ]


@pytest.mark.parametrize("blocker", ["disabled", "fenced"])
def test_oversee_state_is_dropped_when_its_pointer_is_off(
    desk: Desk, capsys: Cap, monkeypatch: MP, blocker: str
) -> None:
    state = wake.pointer_mark("oversee").with_suffix(".typing")
    mark = state.with_suffix(".oversee-owed")
    _ = handoffs.add_handoff(handoffs.HandoffInput("oversee", "T", "M", inbox=True))
    _ = mark.write_text("oversee", encoding="utf-8")
    _ = state.write_text("{}", encoding="utf-8")
    cfg = paths.config_file()
    text = "[oversee]\ninbox_pointer = false\n"
    if blocker == "fenced":
        _ = mark.write_text("wake", encoding="utf-8")
        text = '[inbox_cutover]\ndivision = "oversee"\nmode = "inbox"\n'
    _ = cfg.write_text(text, encoding="utf-8")
    _ = _deliver(capsys, "oversee")
    assert not state.exists()


def test_focusing_a_done_desk_is_not_a_turn(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set("done", turn="none", state_change_seq=4)
    _queue("Check the mount")
    _ = _deliver(capsys)
    desk.set("idle", turn="none", state_change_seq=5)
    assert "no turn started" in _deliver(capsys)
    assert len(desk.prompts()) == 2


def test_sends_stop_at_three_with_one_alert(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set("working")
    _queue("Check the mount")
    _ = _deliver(capsys)
    desk.set(turn="none")
    mark = wake.pointer_mark("sysadmin")
    os.utime(mark, (1000.0, 1000.0))
    out = [_deliver(capsys) for _ in range(10)]
    assert len(desk.prompts()) == 3
    assert "gave up after 3 sends" in out[-1]
    assert mark.stat().st_mtime == 1000.0
    typing = message_screen.load_typing(mark.with_suffix(".typing"))
    assert typing is not None
    assert typing.sends == 3


def _alerts() -> list[str]:
    inbox = handoffs.list_handoffs("oversee", inbox=True)
    return [item.message for item in inbox if "stopped pointing" in item.message]


def _restarting_passes(desk: Desk, capsys: Cap, count: int, start: int = 0) -> str:
    """Run passes against a desk that restarts each time and never starts a turn."""
    out = ""
    for number in range(start, start + count):
        desk.set(turn="none", agent_session=str(number))
        out = _deliver(capsys)
    return out


def _notice_ids() -> list[str]:
    return [item.id for item in handoffs.list_handoffs("sysadmin", inbox=True)]


def test_a_notice_stops_after_ten_sends_and_alerts_once(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    _queue("Old mail")
    _ = _restarting_passes(desk, capsys, 16)
    [old] = _notice_ids()
    assert len(desk.prompts()) == 10
    [alert] = _alerts()
    assert old in alert
    assert "sysadmin" in alert


@pytest.mark.parametrize("priority", ["urgent", "normal"])
def test_new_mail_and_a_healthy_session_are_served_after_the_ceiling(
    desk: Desk, capsys: Cap, monkeypatch: MP, priority: str
) -> None:
    _no_wait(monkeypatch)
    _queue("Old mail")
    _ = _restarting_passes(desk, capsys, 12)
    flags = ["--priority", priority]
    assert cli.main(["handoff", "add", "sys", "Fresh mail", "Body", *flags]) == 0

    desk.set(turn="finished", agent_session="healthy")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)

    text = desk.prompts()[-1][3]
    assert "Fresh mail" in text
    assert "Old mail" not in text
    assert "+1 older unread" in text
    assert ("[URGENT]" in text) is (priority == "urgent")
    _ = _restarting_passes(desk, capsys, 3, start=100)
    assert len(desk.prompts()) == 11
    assert len(_alerts()) == 1


def test_each_notice_keeps_its_own_count(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    _queue("First")
    _ = _restarting_passes(desk, capsys, 6)
    [first] = _notice_ids()
    _queue("Second")
    _ = _restarting_passes(desk, capsys, 14, start=6)
    assert len(desk.prompts()) == 16
    assert len(_alerts()) == 2
    (item,) = [
        i for i in handoffs.list_handoffs("sysadmin", inbox=True) if i.id == first
    ]
    assert handoffs.acknowledge(item, now=5.0) is not None
    _ = _restarting_passes(desk, capsys, 3, start=50)
    assert len(desk.prompts()) == 16
    _queue("Third")
    _ = _restarting_passes(desk, capsys, 1, start=60)
    text = desk.prompts()[-1][3]
    assert "Third" in text
    assert "Second" not in text
    assert "+1 older unread" in text


def test_a_muted_oversee_desk_alerts_the_owner_not_itself() -> None:
    item = handoffs.add_handoff(handoffs.HandoffInput("oversee", "T", "M", inbox=True))
    assert item is not None
    for _ in range(10):
        _ = wake.counted_send("oversee", (item.id,), lambda: "", lambda _: False)

    for _ in range(3):
        _ = message_delivery.flush_pointers(herdr=lambda _: CommandResult(1, ""))

    [brief] = briefs.list_briefs("oversee")
    assert brief.severity == "blocker"
    assert item.id in brief.summary
    assert _alerts() == []


@pytest.mark.parametrize(("turn", "sends"), [("timeout", 3), ("missing", 8)])
def test_a_prompt_that_may_have_typed_counts_as_a_send(
    desk: Desk, capsys: Cap, turn: str, sends: int
) -> None:
    desk.set(turn=turn)
    _queue("Check the mount")
    for _ in range(8):
        _ = _deliver(capsys)
    assert len(desk.prompts()) == sends


def test_urgent_desks_go_first_even_when_tried_more_recently() -> None:
    for queue, priority, tried in (
        ("normal-untried", "normal", None),
        ("normal-tried", "normal", 100.0),
        ("urgent-tried", "urgent", 200.0),
    ):
        _ = handoffs.add_handoff(
            handoffs.HandoffInput(queue, "T", "M", inbox=True, priority=priority)
        )
        if tried is not None:
            state = wake.pointer_mark(queue).with_suffix(".typing")
            state.parent.mkdir(parents=True, exist_ok=True)
            _ = state.write_text("{}", encoding="utf-8")
            os.utime(state, (tried, tried))
    queues = ["normal-tried", "normal-untried", "urgent-tried"]
    assert sorted(queues, key=wake.pass_order) == [
        "urgent-tried",
        "normal-untried",
        "normal-tried",
    ]


def test_an_already_delivered_urgent_notice_does_not_jump_the_queue() -> None:
    old = handoffs.add_handoff(
        handoffs.HandoffInput("aa", "Old", "M", inbox=True, priority="urgent")
    )
    _ = handoffs.add_handoff(handoffs.HandoffInput("aa", "New", "M", inbox=True))
    assert old is not None
    assert handoffs.acknowledge(old, now=5.0) is not None
    assert wake.queue_priority("aa") == wake.priority_rank("normal")


def test_unsent_text_keeps_the_first_failure_time(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set(turn="unsent")
    _queue("Check the mount")
    state = wake.pointer_mark("sysadmin").with_suffix(".typing")
    _ = _deliver(capsys)
    first = message_screen.load_typing(state)
    desk.set(screen=DRAFT)
    _ = _deliver(capsys)
    assert first is not None
    assert message_screen.load_typing(state) == first


def test_oversee_owed_mark_keeps_its_age(desk: Desk, capsys: Cap) -> None:
    desk.set("working", name="oversee")
    _queue("Check the mount")
    _ = handoffs.add_handoff(handoffs.HandoffInput("oversee", "T", "M", inbox=True))
    mark = wake.pointer_mark("oversee").with_suffix(".oversee-owed")
    assert handoffs.mark_oversee_owed(mark)
    os.utime(mark, (1000.0, 1000.0))
    _ = _deliver(capsys, "oversee")
    assert mark.stat().st_mtime == 1000.0


def test_interrupted_check_keeps_the_pointer_owed(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    def die(*_args: object) -> None:
        raise KeyboardInterrupt

    desk.set(turn="none")
    _queue("Check the mount")
    with monkeypatch.context() as patch:
        patch.setattr(message_screen, "turn_started", die)
        with pytest.raises(KeyboardInterrupt):
            _ = _deliver(capsys)
    assert len(desk.prompts()) == 1
    desk.set()
    out = _deliver(capsys)
    assert "Pane notified: 1 pointer(s)." in out, out
    assert len(desk.prompts()) == 2


def test_killed_delivery_keeps_the_pointer_owed(desk: Desk, capsys: Cap) -> None:
    desk.set(turn="kill")
    _queue("Check the mount")
    cli_path = Path(__file__).parents[1] / "scripts" / "agent-ops"
    args = [str(cli_path), "handoff", "deliver", "--skip-messages", "--division", "sys"]
    assert subprocess.run(args, capture_output=True, check=False).returncode == -9
    state = wake.pointer_mark("sysadmin").with_suffix(".typing")
    typing = message_screen.load_typing(state)
    assert typing is not None
    assert typing.sends == 0
    desk.set(completion_seq=9)
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    assert len(desk.prompts()) == 2


def test_handoff_stamped_delivered_still_owes_its_pointer(
    desk: Desk, capsys: Cap
) -> None:
    desk.set("working")
    _queue("Check the mount")
    _ = _deliver(capsys)
    (order,) = [h for h in handoffs.list_handoffs("sysadmin") if not h.inbox]
    assert order.delivered is not None
    assert desk.prompts() == []
    assert wake.pointer_mark("sysadmin").exists()
    desk.set()
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)


def test_retry_does_not_reset_the_pointer_age(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set("working")
    _queue("Check the mount")
    _ = _deliver(capsys)
    mark = wake.pointer_mark("sysadmin")
    os.utime(mark, (1000.0, 1000.0))
    desk.set(turn="none")
    _ = _deliver(capsys)
    assert mark.stat().st_mtime == 1000.0


def test_unreadable_recent_output_holds_the_send(desk: Desk, capsys: Cap) -> None:
    desk.set(no_recent=True)
    _queue("Check the mount")
    assert "could not be read" in _deliver(capsys)
    assert desk.prompts() == []


def test_interactive_background_desk_can_confirm_from_visible_output(
    desk: Desk, capsys: Cap
) -> None:
    desk.set(
        "working",
        background_working=True,
        interactive_ready=True,
        no_recent=True,
        turn="history",
    )
    _queue("Check the mount")
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys)
    assert len(desk.prompts()) == 1


def _pause_sys(paused: bool = True) -> None:
    rows = [{"division": "sysadmin", "since": 1.0}] if paused else []
    path = divisions.state_path() / "paused-divisions.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    divisions.write_json_list(path, rows)


def _sleep_pass(monkeypatch: MP, capsys: Cap) -> None:
    monkeypatch.setattr(desk_sleep, "sleep_desks", lambda *_a: [])
    assert cli.main(["desks", "sleep"]) == 0
    _ = capsys.readouterr()


def _wake_message(capsys: Cap, subject: str) -> str:
    args = ["message", "ovr-sys", "--kind", "wake", "--subject", subject]
    args += ["--body", f"Body of {subject}"]
    assert cli.main(args) == 0
    return capsys.readouterr().out


def test_sleep_pass_holds_ordinary_work_for_a_paused_division(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    desk.set()
    _pause_sys()

    _sleep_pass(monkeypatch, capsys)

    assert desk.prompts() == []
    assert wake.pointer_mark("sysadmin").exists()
    _pause_sys(False)
    _sleep_pass(monkeypatch, capsys)
    assert "Ordinary work" in desk.prompts()[-1][3]


def test_sleep_pass_types_only_the_allowed_notices_of_a_mixed_batch(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    _ = _wake_message(capsys, "Please look at this now")
    desk.set()
    _pause_sys()

    _sleep_pass(monkeypatch, capsys)
    _sleep_pass(monkeypatch, capsys)

    [prompt] = desk.prompts()
    assert "Body of Please look at this now" in prompt[3]
    assert "Ordinary work" not in prompt[3]
    assert wake.pointer_mark("sysadmin").exists()
    _pause_sys(False)
    _sleep_pass(monkeypatch, capsys)
    assert "Ordinary work" in desk.prompts()[-1][3]


@pytest.mark.parametrize(
    "notice", [division_pause.PAUSE_NOTICE, division_pause.RESUME_NOTICE]
)
def test_sleep_pass_types_pause_and_resume_notices(
    desk: Desk, capsys: Cap, monkeypatch: MP, notice: str
) -> None:
    desk.set("working")
    assert desk_notices.wake_notice("sysadmin", "k", notice)
    desk.set()
    _pause_sys()

    _sleep_pass(monkeypatch, capsys)

    assert len(desk.prompts()) == 1


def _timed(flush: str) -> None:
    if flush == "decisions":
        args = argparse.Namespace(decisions_command="tick")
        _ = desk_notices.decisions(lambda: 0, args, time.time())
        return
    args = argparse.Namespace(notify=True, wake=flush == "garden-wake")
    _ = desk_notices.garden(lambda _: 0, args, time.time(), pytest.fail)


@pytest.mark.parametrize("flush", ["garden", "garden-wake", "decisions"])
def test_timed_flushes_hold_ordinary_work_for_a_paused_division(
    desk: Desk, capsys: Cap, flush: str
) -> None:
    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    desk.set()
    _pause_sys()

    _timed(flush)

    assert desk.prompts() == []
    _pause_sys(False)
    _timed(flush)
    assert len(desk.prompts()) == 1


def test_a_confirmed_send_to_a_paused_desk_leaves_no_owed_mark(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    desk.set("working")
    _ = _wake_message(capsys, "Please look at this now")
    desk.set()
    _pause_sys()

    _sleep_pass(monkeypatch, capsys)

    assert len(desk.prompts()) == 1
    assert not wake.pointer_mark("sysadmin").exists()


def test_a_held_pass_releases_a_send_that_was_never_confirmed(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    assert desk_notices.wake_notice("sysadmin", "k", division_pause.PAUSE_NOTICE)
    _pause_sys()
    [pause] = [
        item.id
        for item in handoffs.list_handoffs("sysadmin", inbox=True)
        if item.message == division_pause.PAUSE_NOTICE
    ]
    # A pass killed mid-send leaves the watermark and the typing state.
    _ = wake.prompt_with_watermark("sysadmin", (pause,), lambda: "")
    state = wake.pointer_mark("sysadmin").with_suffix(".typing")
    typing = message_screen.Typing(
        pause, "Agent Ops: lost", 0, time.time(), "working", "", "", 0, ""
    )
    message_screen.save_typing(state, typing)
    desk.set()

    _sleep_pass(monkeypatch, capsys)

    assert len(desk.prompts()) == 1


@pytest.mark.parametrize("division", ["sys", ""])
def test_explicit_deliver_still_types_into_a_paused_division(
    desk: Desk, capsys: Cap, division: str
) -> None:
    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    desk.set()
    _pause_sys()
    assert "Pane notified: 1 pointer(s)." in _deliver(capsys, division)


@pytest.mark.parametrize("flush", ["timer deliver", "tick outcomes"])
def test_the_tick_timer_holds_ordinary_work_for_a_paused_division(
    desk: Desk, capsys: Cap, flush: str
) -> None:
    def run() -> None:
        if flush == "tick outcomes":
            desk_cli.notify_outcomes(())
        else:
            args = ["handoff", "deliver", "--skip-messages", "--timed"]
            assert cli.main(args) == 0
        _ = capsys.readouterr()

    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    desk.set()
    _pause_sys()

    run()

    assert desk.prompts() == []
    _pause_sys(False)
    run()
    assert len(desk.prompts()) == 1


def _held_work(desk: Desk, capsys: Cap) -> None:
    desk.set("working")
    _queue("Ordinary work")
    _ = _deliver(capsys)
    desk.set()
    _pause_sys()


@pytest.mark.parametrize("path", ["rotate", "tick wake", "start", "brief"])
def test_every_automatic_flush_holds_ordinary_work_for_a_paused_division(
    desk: Desk, capsys: Cap, monkeypatch: MP, path: str
) -> None:
    _held_work(desk, capsys)
    if path == "rotate":
        monkeypatch.setattr(oversee, "cmd_oversee_args", lambda *_: 0)
        monkeypatch.setattr(division_ready_stall, "check_plan_units", lambda *_: None)
        args = argparse.Namespace(rotate=True, handoff_pane="")
        assert desk_cli.oversee_cmd(args, pytest.fail, time.time()) == 0
    elif path == "start":
        args = argparse.Namespace(spawn_route=True)
        assert desk_cli.start_cmd(lambda *_: 0, args, time.time(), ".") == 0
    elif path == "tick wake":
        assert not wake.flush_pointer("sysadmin")
    else:
        assert desk_notices.wake_notice("sysadmin", "brief:b-1", "Brief", flush=True)

    assert desk.prompts() == []


def test_a_paused_desk_gets_the_sleep_request_and_nothing_else(
    desk: Desk, capsys: Cap
) -> None:
    _held_work(desk, capsys)
    division = divisions.load_divisions()["sysadmin"]
    leader = Leader(None, division, "sys:ovr", "w1", "idle", name="ovr-sys")

    assert not desk_handoff.request_handoff(division, leader, make_runner("herdr"))

    [prompt] = desk.prompts()
    assert "sys:ovr is idle and will sleep" in prompt[3]
    assert "Ordinary work" not in prompt[3]


def test_a_timed_retry_holds_ordinary_work_for_a_paused_division(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _held_work(desk, capsys)
    with monkeypatch.context() as broken:
        failed = wake.WakeResult("failed", "ovr-sys", detail="disk full")
        broken.setattr(wake, "wake_agent", lambda *_a, **_k: failed)
        args = ["message", "ovr-sys", "--kind", "wake", "--subject"]
        assert cli.main([*args, "Please look at this now", "--body", "Sent body"])
    assert desk.prompts() == []

    assert cli.main(["message", "check-stale"]) == 0

    [prompt] = desk.prompts()
    assert "Sent body" in prompt[3]
    assert "Ordinary work" not in prompt[3]


def _wake(target: str) -> int:
    args = ["message", target, "--kind", "wake", "--subject"]
    return cli.main([*args, "Please look at this now", "--body", "Body"])


@pytest.mark.parametrize("target", ["med:ovr", "ovr:med", "ovr-med"])
def test_a_wake_reaches_a_stopped_desk_by_any_of_its_names(
    desk: Desk, target: str
) -> None:
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "agent-ops" / "config.toml"
    with config.open("a", encoding="utf-8") as stream:
        _ = stream.write('[divisions.media]\nshort = "med"\n')

    assert _wake(target) == 0

    [item] = handoffs.list_handoffs(inbox=True)
    assert (item.division, item.title) == ("media", "Message for ovr-med")


@pytest.mark.parametrize("target", ["w9:p9", "nobody:ovr"])
def test_a_wake_to_an_unknown_target_leaves_nothing_to_retry(
    desk: Desk, capsys: Cap, target: str
) -> None:
    assert _wake(target) == 1
    assert f"no desk or pane matches '{target}'" in capsys.readouterr().err

    [receipt] = message_receipts.list_receipts()
    assert not message_receipts.undelivered(receipt)


def test_a_refusal_while_herdr_is_down_keeps_its_retry(desk: Desk) -> None:
    request = message.DeliveryRequest(
        "w9:p9",
        "Please look at this now",
        "Body",
        "wake",
        herdr=lambda _: CommandResult(1, ""),
    )

    _ = message_delivery.send(request)

    [receipt] = message_receipts.list_receipts()
    assert message_receipts.undelivered(receipt)


def test_a_pass_that_raises_leaves_no_held_file(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _held_work(desk, capsys)
    _sleep_pass(monkeypatch, capsys)
    held = wake.pointer_mark("sysadmin").with_suffix(".held")
    assert held.exists()

    def broken(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(message_pointer, "release", broken)
    with pytest.raises(OSError, match="disk full"):
        _ = message_delivery.flush_pointers(
            herdr=make_runner("herdr"), hold_paused=division_pause.TIMED_NOTICES
        )

    assert not held.exists()


def _inbox(division: str, title: str) -> str:
    item = handoffs.add_handoff(handoffs.HandoffInput(division, title, "M", inbox=True))
    assert item is not None
    return item.id


def _cap(queue: str, *ids: str) -> None:
    for _ in range(10):
        _ = wake.counted_send(queue, ids, lambda: "", lambda _: False)


def _alert_pass() -> None:
    _ = message_delivery.flush_pointers(herdr=lambda _: CommandResult(1, ""))


@pytest.mark.parametrize("queue", ["sysadmin", "oversee"])
def test_one_alert_per_desk_lists_every_capped_notice(queue: str) -> None:
    first, second = _inbox(queue, "A"), _inbox(queue, "B")
    _cap(queue, first, second)
    _alert_pass()
    _alert_pass()

    def texts() -> list[str]:
        if queue == "oversee":
            return [brief.summary for brief in briefs.list_briefs("oversee")]
        return _alerts()

    [alert] = texts()
    assert first in alert
    assert second in alert
    third = _inbox(queue, "C")
    _cap(queue, third)
    _alert_pass()
    [later] = [text for text in texts() if text != alert]
    assert third in later
    assert first not in later


def test_an_unreadable_send_count_is_capped_and_alerted(desk: Desk) -> None:
    missing, words, fine = (_inbox("sysadmin", t) for t in ("A", "B", "C"))
    path = wake.notified_mark("sysadmin").with_suffix(".sends")
    rows = [{"id": missing}, {"id": words, "sends": "many"}, {"id": fine, "sends": 1}]
    _ = path.write_text(json.dumps(rows), encoding="utf-8")

    ids, _headline = wake.unread_batch("sysadmin")
    _alert_pass()

    assert ids == (fine,)
    [alert] = _alerts()
    assert missing in alert
    assert words in alert
    assert fine not in alert


def test_two_passes_at_once_file_one_owner_brief(monkeypatch: MP) -> None:
    _cap("oversee", _inbox("oversee", "A"))
    real_brief, real_lock = briefs.add_brief, wake.alert_lock
    in_brief, second_at_lock = threading.Event(), threading.Event()

    @contextmanager
    def gated_lock() -> Iterator[None]:
        if in_brief.is_set():
            second_at_lock.set()
        with real_lock():
            yield

    def slow(item: briefs.BriefInput) -> object:
        in_brief.set()
        assert second_at_lock.wait(timeout=5.0)
        return real_brief(item)

    monkeypatch.setattr(wake, "alert_lock", gated_lock)
    monkeypatch.setattr(briefs, "add_brief", slow)
    first = threading.Thread(target=_alert_pass)
    second = threading.Thread(target=_alert_pass)
    first.start()
    try:
        assert in_brief.wait(timeout=5.0)
        second.start()
        second.join(timeout=30)
    finally:
        second_at_lock.set()
        first.join(timeout=30)

    assert len(briefs.list_briefs("oversee")) == 1


def test_a_send_under_a_legacy_queue_name_keeps_the_capped_rows(desk: Desk) -> None:
    old, new = _inbox("sysadmin", "A"), _inbox("sysadmin", "B")
    _cap("sysadmin", old)

    _ = wake.counted_send("agent:ovr-sys", (new,), lambda: "", lambda _: False)

    ids, _headline = wake.unread_batch("sysadmin")
    assert ids == (new,)


def test_resending_a_capped_wake_says_the_limit_is_reached(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    desk.set(turn="none", agent_session="0")
    assert "send limit" not in _wake_message(capsys, "Try the same subject again")
    _ = _restarting_passes(desk, capsys, 12, start=1)
    sent = len(desk.prompts())

    out = _wake_message(capsys, "Try the same subject again")

    assert len(desk.prompts()) == sent
    assert "reached its send limit" in out


def test_background_working_with_interactive_ready_is_idle_eligible() -> None:
    bg_agent: dict[str, object] = {
        "name": "ovr-sys",
        "agent_status": "working",
        "background_working": True,
        "interactive_ready": True,
        "focused": False,
    }

    def empty(_args: list[str]) -> CommandResult:
        return CommandResult(0, EMPTY)

    assert message_focus_idle.idle_hold("ovr-sys", bg_agent, empty) == ""
    assert "draft" in message_focus_idle.idle_hold(
        "ovr-sys", bg_agent, lambda _args: CommandResult(0, DRAFT)
    )
    assert "session-rating" in message_focus_idle.idle_hold(
        "ovr-sys", bg_agent, lambda _args: CommandResult(0, SURVEY)
    )
    assert "focused" in message_focus_idle.idle_hold(
        "ovr-sys", bg_agent | {"focused": True}, empty
    )
    assert "working" in message_focus_idle.idle_hold(
        "ovr-sys", bg_agent | {"background_working": False}, empty
    )
    assert "working" in message_focus_idle.idle_hold(
        "ovr-sys", bg_agent | {"interactive_ready": False}, empty
    )


def test_urgent_idle_hold_bypasses_working_and_focus_but_respects_draft_and_survey() -> (
    None
):
    busy_focused: dict[str, object] = {
        "name": "ovr-sys",
        "agent_status": "working",
        "background_working": False,
        "interactive_ready": False,
        "focused": True,
    }
    assert (
        message_focus_idle.urgent_hold(
            "ovr-sys", busy_focused, lambda _args: CommandResult(0, EMPTY)
        )
        == ""
    )
    assert "draft" in message_focus_idle.urgent_hold(
        "ovr-sys", busy_focused, lambda _args: CommandResult(0, DRAFT)
    )
    assert "session-rating" in message_focus_idle.urgent_hold(
        "ovr-sys", busy_focused, lambda _args: CommandResult(0, SURVEY)
    )


def test_handoff_deliver_urgent_bypasses_working_and_focus_holds(
    desk: Desk, capsys: Cap, monkeypatch: MP
) -> None:
    _no_wait(monkeypatch)
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("sysadmin", "Urgent check", "Act now")
    )
    desk.set(status="working", focused=True, ready=False, screen=DRAFT)
    assert cli.main(["handoff", "deliver", "--division", "sysadmin", "--urgent"]) == 0
    assert "draft" in capsys.readouterr().out
    assert desk.prompts() == []

    desk.set(status="working", focused=True, ready=False, screen=SURVEY)
    assert cli.main(["handoff", "deliver", "--division", "sysadmin", "--urgent"]) == 0
    assert "session-rating" in capsys.readouterr().out
    assert desk.prompts() == []

    desk.set(status="working", focused=True, ready=False, screen=EMPTY)
    assert cli.main(["handoff", "deliver", "--division", "sysadmin", "--urgent"]) == 0
    out = capsys.readouterr().out
    assert "Pane notified: 1 pointer(s)." in out
    assert len(desk.prompts()) == 1
