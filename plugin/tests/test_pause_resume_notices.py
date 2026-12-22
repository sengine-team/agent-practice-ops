"""Resume tells a lead it is active and clears holds that only restated the pause."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
import test_desks as desks
from agent_ops import (
    cli,
    desk_hook,
    desk_idle,
    desk_notices,
    division_pause,
    handoffs,
    leader_load,
    merge_holds,
    merge_holds_cli,
    wake,
)
from test_desks import divs as divs

KEY = "ready-work:agent-practice:abc123"
REASON = "Owner directive b-1 pauses the division until resumed."


def _pause_holds_open() -> list[str]:
    return [h.id for h in merge_holds.load_holds() if h.released is None]


def test_resume_sends_an_active_notice(divs: desks.Divs) -> None:
    del divs
    sent: list[tuple[str, str]] = []
    desk_hook.register_resume(lambda t, b: sent.append((t, b)) or "sent")
    _ = division_pause.change(["ap"], pause=True, now=1.0)
    _ = division_pause.change(["ap"], pause=False, now=2.0)
    assert sent == [("agent-practice", division_pause.RESUME_NOTICE)]
    assert "active" in division_pause.RESUME_NOTICE


def test_resume_settles_generated_notices_before_wake(divs: desks.Divs) -> None:
    division = "agent-practice"
    agent = f"ovr-{divs[division].tag}"
    quoted = f"Earlier instructions quoted: {division_pause.PAUSE_NOTICE}"
    title = f"Message for {agent}"
    _ = handoffs.add_handoff(
        handoffs.HandoffInput(division, title, division_pause.PAUSE_NOTICE, inbox=True)
    )
    assert desk_notices.wake_notice(division, "discussion-of-pause", quoted)
    desk_hook.register_resume(desk_notices.resume_notice)
    _ = division_pause.change(["ap"], pause=True, now=1.0)
    assert desk_notices.wake_notice(
        division, "division-paused", division_pause.PAUSE_NOTICE
    )
    pause_id = wake.receipt_id(division, division_pause.PAUSE_NOTICE, "division-paused")
    seen: list[str] = []

    def on_wake(target: str, reason: str) -> str:
        assert target == division
        assert division not in division_pause.paused()
        assert wake.pointer_mark(division).read_text(encoding="utf-8") == agent
        stale = handoffs.find_handoff(pause_id)
        assert stale is not None
        assert stale.done is not None
        assert {
            (i.title, i.message) for i in handoffs.list_handoffs(division, inbox=True)
        } == {
            (title, quoted),
            (title, division_pause.PAUSE_NOTICE),
            (title, division_pause.RESUME_NOTICE),
        }
        seen.append(reason)
        return "started"

    desk_hook.register(on_wake)
    assert division_pause.change(["ap"], pause=False, now=2.0) == [
        "agent-practice: resumed."
    ]
    assert seen == ["division resumed"]


def test_repeated_pause_and_resume_queue_fresh_notices(divs: desks.Divs) -> None:
    del divs
    snap = desk_idle.Herdr.read(desks.FakeHerdr(leader="working"))
    desk_hook.register_pause(
        lambda t, b: leader_load.pause_notice(t, b, snap, desk_notices.wake_notice)
    )
    desk_hook.register_resume(desk_notices.resume_notice)
    for moment in (1.0, 3.0):
        _ = division_pause.change(["ap"], pause=True, now=moment)
        _ = division_pause.change(["ap"], pause=False, now=moment + 1)
    items = handoffs.list_handoffs("agent-practice", include_done=True)
    notices = [i for i in items if i.message == division_pause.PAUSE_NOTICE]
    assert len({i.id for i in notices if i.done is not None}) == 2
    resumes = [i for i in items if i.message == division_pause.RESUME_NOTICE]
    assert len({i.id for i in resumes}) == 2


def test_a_pause_hold_is_refused_while_the_division_is_active() -> None:
    refused = merge_holds_cli.add_refusal(KEY, REASON, frozenset())
    assert refused is not None
    assert "not paused" in refused
    assert (
        merge_holds_cli.add_refusal(KEY, REASON, frozenset({"agent-practice"})) is None
    )
    assert merge_holds_cli.add_refusal(KEY, "owner-review", frozenset()) is None


HOLD_ADD = ("hold", "add", KEY, "--reason", REASON)


def test_hold_add_cli_refuses_a_pause_hold_for_an_active_division(
    divs: desks.Divs, capsys: pytest.CaptureFixture[str]
) -> None:
    del divs
    assert cli.main([*HOLD_ADD, "--authority", "owner"]) == 1
    assert "not paused" in capsys.readouterr().err
    assert _pause_holds_open() == []


@pytest.mark.parametrize("caller", ["terminal", "worker"])
def test_resume_keeps_and_reports_owner_holds(
    divs: desks.Divs, monkeypatch: pytest.MonkeyPatch, caller: str
) -> None:
    del divs
    for key in merge_holds.OWNER_ONLY_ENVS:
        monkeypatch.delenv(key, raising=False)
    if caller == "worker":
        monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-1")
    _ = division_pause.change(["ap"], pause=True, now=time.time())
    hold = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "owner"))
    desk_hook.register_resume(desk_notices.resume_notice)
    lines = division_pause.change(["ap"], pause=False, now=time.time())
    assert any(
        f"pause hold {hold.id} still open: owner release required" in line
        for line in lines
    )
    assert merge_holds.load_holds() == [hold]


def test_authorized_resume_releases_only_pause_only_lead_hold(
    divs: desks.Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    del divs
    for key in merge_holds.OWNER_ONLY_ENVS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AGENT_RUNS_MODE", "route")
    _ = division_pause.change(["ap"], pause=True, now=1.0)
    hold = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "lead"))
    mixed = merge_holds.add_hold(
        merge_holds.new_hold(KEY, f"{REASON} Blocker remains open.", "lead")
    )
    desk_hook.register_resume(desk_notices.resume_notice)
    _ = division_pause.change(["ap"], pause=False, now=2.0)
    assert _pause_holds_open() == [mixed.id]
    released = next(item for item in merge_holds.load_holds() if item.id == hold.id)
    assert released.release_note == "division agent-practice resumed"


def test_queue_failure_keeps_hold_diagnostics(
    divs: desks.Divs, monkeypatch: pytest.MonkeyPatch
) -> None:
    del divs
    hold = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "owner"))
    monkeypatch.setattr(
        wake, "wake_agent", lambda agent, *_a, **_kw: wake.WakeResult("failed", agent)
    )
    assert desk_notices.resume_notice("ap", division_pause.RESUME_NOTICE) == (
        f"failed: not queued; pause hold {hold.id} still open: owner release required"
    )
    assert _pause_holds_open() == [hold.id]


@pytest.mark.parametrize("broken", ["holds", "notices"])
def test_resume_wakes_every_desk_when_a_store_is_unreadable(
    divs: desks.Divs, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    del divs
    names = ["agent-practice", "zz-later"]
    _ = division_pause.change(names, pause=True, now=1.0)
    if broken == "holds":
        _ = merge_holds.store_path().write_text("{bad", encoding="utf-8")
    else:

        def unreadable(*_a: object, **_kw: object) -> list[handoffs.Handoff]:
            raise OSError("handoffs unreadable")

        monkeypatch.setattr(handoffs, "list_handoffs", unreadable)
    woken: list[str] = []
    desk_hook.register(lambda target, _reason: woken.append(target) or "started")
    desk_hook.register_resume(desk_notices.resume_notice)
    lines = division_pause.change(names, pause=False, now=2.0)
    assert woken == names
    assert any("agent-practice resume notice failed:" in line for line in lines)


def test_pause_holds_deduplicate_only_active_same_authority(divs: desks.Divs) -> None:
    del divs
    lead = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "lead"))
    owner = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "owner"))
    assert owner.id != lead.id
    assert merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "lead")) == lead
    assert isinstance(merge_holds.release_hold(lead.id, {}), merge_holds.Hold)
    fresh = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "lead"))
    assert fresh.id != lead.id
    assert _pause_holds_open() == [owner.id, fresh.id]


@pytest.mark.parametrize("preempted", [False, True])
def test_repause_waits_for_resume_notice_and_wake(
    divs: desks.Divs, *, preempted: bool
) -> None:
    del divs
    started, paused = Event(), Event()
    order: list[str] = []
    _ = division_pause.change(["ap"], pause=True, now=1)

    def repause() -> None:
        started.set()
        _ = division_pause.change(["ap"], pause=True, now=3, preempted=preempted)
        _ = merge_holds.add_hold(merge_holds.new_hold(KEY, REASON, "lead"))
        paused.set()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def resume(target: str, body: str) -> str:
            _ = pool.submit(repause)
            assert started.wait(5)
            assert not paused.wait(0.2)
            order.append("resume")
            return desk_notices.resume_notice(target, body)

        desk_hook.register_resume(resume)
        desk_hook.register_pause(lambda *_: order.append("pause") or "sent")
        desk_hook.register(lambda *_: order.append("wake") or "started")
        _ = division_pause.change(["ap"], pause=False, now=2)
    assert paused.is_set()
    assert order == ["resume", "wake", "pause"]
    assert "agent-practice" in division_pause.paused()
    assert len(_pause_holds_open()) == 1
