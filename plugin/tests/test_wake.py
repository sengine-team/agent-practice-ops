"""Tests for durable out-of-band agent messaging and stuck-handoff scan."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean_hold,
    cli,
    divisions,
    handoff_store,
    handoffs,
    handoffs_deliver,
    message_receipts,
    message_stale,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.dispatch_worktree_store import DispatchWorktree, upsert_record
from agent_ops.handoff_messages import SourceMessage, add_source_message

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agent_ops.dispatch_worktree_store import WorktreeStatus


def test_wake_queues_one_deduplicated_inbox_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    options = wake.WakeOptions(key="wake:ap")
    first = wake.wake_agent("ovr-ap", "Keep queued", opts=options)
    second = wake.wake_agent("ovr-ap", "Updated body", opts=options)

    assert first.outcome == second.outcome == "queued"
    assert first.detail == second.detail
    (queued,) = handoffs.list_handoffs("agent:ovr-ap", inbox=True)
    assert queued.message == "Keep queued"
    assert queued.id == first.detail
    assert wake.pointer_queues() == {"agent:ovr-ap": "ovr-ap"}
    acknowledged = handoffs.acknowledge(queued, now=20.0)
    assert acknowledged is not None
    assert acknowledged.delivered == 20.0


def test_wake_retries_unsent_receipt_without_rearming_announced_receipt() -> None:
    target, queue = "worker", "agent:worker"
    opts = wake.WakeOptions(key="same")
    first = wake.wake_agent(target, "Body", opts=opts)
    mark = wake.pointer_mark(queue)
    mark.unlink()

    assert wake.wake_agent(target, "Body", opts=opts) == first
    assert mark.exists()
    mark.unlink()
    _ = wake.record_notified(queue, [first.detail], [first.detail])

    assert wake.wake_agent(target, "Body", opts=opts) == first
    assert not mark.exists()


def test_wake_uses_explicit_recipient_and_rejects_unsafe_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    queued = wake.wake_agent(
        "worker",
        "Body",
        division="dispatch:d-1",
        opts=wake.WakeOptions(key="clean:d-1"),
    )
    unsafe = wake.wake_agent("worker", "Body", division="../outside")
    assert queued.outcome == "queued"
    assert handoffs.find_handoff(queued.detail) is not None
    assert unsafe.outcome == "failed"


def test_wake_writes_to_its_explicit_state_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default_state = tmp_path / "default"
    scratch_state = tmp_path / "scratch" / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(default_state))
    result = wake.wake_agent(
        "worker",
        "Body",
        division="dispatch:d-1",
        opts=wake.WakeOptions(key="clean:d-1", state_dir=scratch_state),
    )
    assert result.outcome == "queued"
    assert not handoffs.division_file("dispatch:d-1", inbox=True).exists()
    assert (
        handoffs.read_handoffs(
            handoffs.division_file("dispatch:d-1", inbox=True, state_dir=scratch_state)
        )[0].id
        == result.detail
    )


def test_wake_defers_oversee_inbox_during_unfinished_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state" / "agent-ops"
    config = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    (config / "agent-ops").mkdir(parents=True)
    (config / "agent-ops" / "config.toml").write_text(
        '[inbox_cutover]\ndivision = "oversee"\nmode = "inbox"\n'
    )
    journal = state / "handoffs" / ".oversee-inbox-migration"
    journal.parent.mkdir(parents=True)
    journal.write_text('[{"id": "h-moving"}]')

    result = wake.wake_agent(
        "oversee", "Migrate safely", opts=wake.WakeOptions(state_dir=state)
    )

    assert result.outcome == "deferred"
    assert result.detail == "Oversee inbox cutover"
    assert not handoffs.division_file("oversee", inbox=True, state_dir=state).exists()


def test_source_message_advances_only_current_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = divisions.Division("agent-practice")
    monkeypatch.setattr(divisions, "load_divisions", lambda: {desk.name: desk})
    source = handoffs.add_handoff(
        handoffs.HandoffInput(desk.name, "Source", "Body"), receipt="h-source"
    )
    _ = add_source_message(
        handoffs.HandoffInput(f"agent:{desk.name}", "Pointer", "Body"),
        SourceMessage(source.id, "queued"),
    )
    assert [p.stem for p in handoffs.handoffs_dir().glob("inbox/*.json")] == [desk.name]
    delivered_source = handoffs.find_handoff(source.id)
    assert delivered_source is not None
    assert delivered_source.delivered is not None

    stale = wake.wake_agent(
        "ovr-ap",
        "Second pointer",
        division="agent-practice",
        opts=wake.WakeOptions(key="source:second", source_id=source.id),
    )
    assert stale.outcome == "deferred"
    assert handoffs.find_handoff(stale.detail) is None

    reminder_source = handoffs.add_handoff(
        handoffs.HandoffInput("agent-practice", "Reminder", "Body"),
        receipt="h-reminder",
    )
    prepared = handoffs.update_handoff(
        reminder_source.id,
        lambda item: replace(item, delivered=1.0, reminders=2),
    )
    assert prepared is not None
    reminder = wake.wake_agent(
        "ovr-ap",
        "Reminder pointer",
        division="agent-practice",
        opts=wake.WakeOptions(
            key="source:reminder",
            source_id=reminder_source.id,
            source_state="open",
            source_generation=2,
        ),
    )
    assert reminder.outcome == "queued"
    updated_reminder = handoffs.find_handoff(reminder_source.id)
    assert updated_reminder is not None
    assert updated_reminder.reminders == 3


def test_notice_retry_after_interrupted_source_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = handoffs.add_handoff(
        handoffs.HandoffInput("desk", "Check receipts", "Review")
    )
    source_path = handoffs.division_file(source.division)
    write = divisions.write_json_list

    def interrupt(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
        if path == source_path:
            raise OSError("source write interrupted")
        write(path, rows)

    with monkeypatch.context() as patch:
        patch.setattr(divisions, "write_json_list", interrupt)
        assert handoffs_deliver.deliver_pending(now=10) == ([], ["desk"])
    (notice,) = handoffs.list_handoffs("desk", inbox=True)
    first_receipt = handoffs.acknowledge(notice, now=11)
    assert handoffs.find_handoff(source.id) == source
    sent, failed = handoffs_deliver.deliver_pending(now=12)
    assert [item.id for item in sent] == [source.id]
    assert not failed
    assert handoffs.find_handoff(notice.id) == first_receipt
    assert not handoffs.list_handoffs("desk", inbox=True)


def test_scan_and_delivery_skip_obsolete_decision_handoffs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert wake.scan_stuck_handoffs(state, now=5000.0) == []
    folder = state / "handoffs"
    folder.mkdir(parents=True)
    defaults = {"division": "oversee", "message": "m", "created": 1000.0}
    entries = [
        {"id": "h-old", "title": "Stuck mirror"},
        {"id": "h-fresh", "title": "Fresh task", "created": 4000.0},
        {"id": "h-delivered", "title": "No action", "delivered": 3200.0},
        {"id": "h-recent", "title": "Delivered recently", "delivered": 3201.0},
        {
            "id": "h-linked",
            "title": "Run started",
            "delivered": 1100.0,
            "runs": ["r-linked"],
        },
        {"id": "h-done", "title": "Finished", "delivered": 1100.0, "done": 1200.0},
        {"id": "h-old-dialog", "title": "Superseded dialog"},
        {"id": "h-cleared-primary-review", "title": "Cleared question review"},
        {"id": "h-live-dialog", "title": "Visible dialog"},
        {"id": "h-cleared-review", "title": "Cleared question recovery"},
        {"id": "h-cleared-stale", "title": "Cleared stale dialog"},
        {"id": "h-cleared-stale-legacy", "title": "Cleared legacy stale dialog"},
    ]
    (folder / "oversee.json").write_text(
        json.dumps([defaults | entry for entry in entries])
    )
    (folder / "broken.json").write_text("{not-json")
    (state / "decisions.json").write_text(
        json.dumps(
            [
                {"kind": "unknown", "cleared": 1100.0, "route_receipt": "h-old-dialog"},
                {
                    "kind": "question",
                    "cleared": 1200.0,
                    "route_receipt": "h-old",
                    "review_receipt": "h-cleared-primary-review",
                    "review-recovery-parent_receipt": "h-cleared-review",
                    "stale-oversee_receipt": "h-cleared-stale",
                    "stale_receipt": "h-cleared-stale-legacy",
                },
                {
                    "kind": "question",
                    "active": False,
                    "cleared": None,
                    "review-recovery-oversee_receipt": "h-live-dialog",
                },
            ]
        )
    )
    assert wake.scan_stuck_handoffs(state, now=5000.0) == [
        "handoff: stuck >30m [oversee] h-old — Stuck mirror",
        "handoff: delivered without action for 30m [oversee] h-delivered — No action"
        " (close: agent-ops handoff done h-delivered, or link a run:"
        " agent-ops start <length> <goal> --handoff h-delivered)",
        "handoff: stuck >30m [oversee] h-live-dialog — Visible dialog",
    ]

    monkeypatch.setattr(
        wake,
        "wake_agent",
        lambda target, *_a, **_kw: wake.WakeResult("queued", target),
    )
    delivered, failed = handoffs_deliver.deliver_pending(now=5000.0)
    assert not failed
    assert [item.id for item in delivered] == ["h-old", "h-fresh", "h-live-dialog"]


@pytest.fixture
def follow_up_pair() -> tuple[handoffs.Handoff, handoffs.Handoff]:
    dep = handoffs.add_handoff(
        handoffs.HandoffInput("investigation", "Runner", "Check runner"), now=100
    )
    follow = handoffs.add_handoff(
        handoffs.HandoffInput(
            "desk", "Review result", "Read the receipt", after_handoff=dep.id
        ),
        now=110,
    )
    return dep, follow


@pytest.mark.parametrize("verb", ["Closed", "Resolved"])
def test_dependency_brief_wakes_only_its_waiter_once(
    follow_up_pair: tuple[handoffs.Handoff, handoffs.Handoff], verb: str
) -> None:
    dep, follow = follow_up_pair
    _ = handoffs.link_run(dep.id, "r-investigation")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "investigation",
            "Runner update",
            "Still checking.",
            "info",
            run_id="r-investigation",
        ),
        now=111,
    )
    assert handoffs_deliver.deliver_pending(division="desk", now=112) == ([], [])
    closure = f"{verb} handoff {dep.id}."
    title, summary = "Runner result", f"{closure} Checks passed."
    if verb == "Resolved":
        title, summary = closure, "Checks passed."
    result = briefs.add_brief(
        briefs.BriefInput(dep.division, title, summary, "info"), now=113
    )
    sent, failed = handoffs_deliver.deliver_pending(division="desk", now=113)
    assert ([item.id for item in sent], failed) == ([follow.id], [])
    (notice,) = handoffs.list_handoffs("desk", inbox=True)
    assert follow.id in notice.message
    assert dep.id in notice.message
    assert result.id in notice.message
    assert notice.delivered is None
    _ = handoffs.mark_done(dep.id, now=115)
    assert handoffs_deliver.deliver_pending(division="desk", now=2000) == ([], [])
    assert handoffs.list_handoffs("desk", inbox=True) == [notice]


@pytest.mark.parametrize(
    ("created", "division", "summary"),
    [
        (105, "investigation", "Reconciled reports mentioning {id}."),
        (105, "investigation", "Closed handoff {id}."),
        (110, "investigation", "Closed handoff {id}."),
        (111, "investigation", "Closed handoff {id} is quoted in an old report."),
        (111, "other", "Closed handoff {id}."),
        (1910, "investigation", "Closed handoff {id}."),
    ],
)
def test_unqualified_dependency_brief_waits_for_fallback(
    follow_up_pair: tuple[handoffs.Handoff, handoffs.Handoff],
    created: float,
    division: str,
    summary: str,
) -> None:
    dep, follow = follow_up_pair
    _ = briefs.add_brief(
        briefs.BriefInput(
            division, "Reconciliation", summary.format(id=dep.id), "info"
        ),
        now=created,
    )
    assert handoffs_deliver.deliver_pending(division="desk", now=112) == ([], [])
    assert handoffs.find_handoff(follow.id) == follow
    assert handoffs_deliver.deliver_pending(division="desk", now=1909) == ([], [])
    sent, failed = handoffs_deliver.deliver_pending(division="desk", now=1910)
    assert ([item.id for item in sent], failed) == ([follow.id], [])
    (notice,) = handoffs.list_handoffs("desk", inbox=True)
    assert "Dependency brief" not in notice.message


def _reminder_is_closed(state: Path, status: str, worktree: Path) -> bool:
    repo = state.parent / "repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    record = DispatchWorktree(
        "d-1", "media", str(repo), str(worktree), "b", "base", "worker", 1.0
    )
    upsert_record(replace(record, status=status), state)
    reminder = wake.receipt_id("dispatch:d-1", "", "clean:d-1")
    return reminder in wake.obsolete_decision_receipts(state)


@pytest.mark.parametrize(
    ("status", "present", "closed"),
    [
        ("merged", False, True),
        ("reaped", False, True),
        ("reaped", True, False),
        # A checkout left behind is judged by Garden, which can ask Git.
        ("merged", True, False),
        ("active", False, False),
        ("conflict", False, False),
        ("failed", False, False),
        ("returned", False, False),
        ("reverted", False, False),
    ],
)
def test_a_clean_reminder_closes_only_with_evidence(
    tmp_path: Path, status: WorktreeStatus, present: bool, closed: bool
) -> None:
    worktree = tmp_path / "wt"
    if present:
        # Not a checkout Git can read, so what it holds is unknown.
        (worktree / "left").mkdir(parents=True)
    assert _reminder_is_closed(tmp_path / "state", status, worktree) is closed


def test_a_clean_reminder_without_a_record_stays_open(tmp_path: Path) -> None:
    assert wake.obsolete_decision_receipts(tmp_path) == set()


def test_handoff_list_drops_the_reminder_of_a_merged_dispatch(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scratch_state = divisions.state_path()
    assert scratch_state.is_relative_to(tmp_path.parent)
    opts = wake.WakeOptions(key="clean:d-1", state_dir=scratch_state)
    queued = wake.wake_agent(
        "worker", "Commit your changes", division="dispatch:d-1", opts=opts
    )
    assert queued.outcome == "queued"
    argv = ["handoff", "list", "--division", "dispatch:d-1", "--inbox"]
    assert cli.main(argv) == 0
    assert queued.detail in capsys.readouterr().out

    assert _reminder_is_closed(scratch_state, "merged", tmp_path / "gone")

    assert cli.main(argv) == 0
    assert queued.detail not in capsys.readouterr().out


@pytest.mark.parametrize("lost", ["repo", "parent", "denied"])
def test_an_unprovable_absence_keeps_the_reminder(tmp_path: Path, lost: str) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    parent = tmp_path / "trees"
    parent.mkdir()
    worktree = parent / "wt"
    if lost == "repo":
        (repo / ".git").rmdir()
    elif lost == "parent":
        parent.rmdir()
    record = DispatchWorktree(
        "d-1", "media", str(repo), str(worktree), "b", "base", "worker", 1.0
    )
    upsert_record(replace(record, status="merged"), state)
    reminder = wake.receipt_id("dispatch:d-1", "", "clean:d-1")
    parent_mode = 0o000 if lost == "denied" else 0o755
    if parent.exists():
        parent.chmod(parent_mode)
    try:
        assert reminder not in wake.obsolete_decision_receipts(state)
    finally:
        if parent.exists():
            parent.chmod(0o755)


@pytest.mark.parametrize(("status", "closed"), [("merged", True), ("active", False)])
def test_the_receipt_send_nudge_writes_closes_with_its_dispatch(
    tmp_path: Path, status: WorktreeStatus, closed: bool
) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".worktrees").mkdir()
    worktree = repo / ".worktrees" / "dispatch-d-1"
    record = DispatchWorktree(
        "d-1", "media", str(repo), str(worktree), "b", "base", "worker", 1.0
    )
    upsert_record(record, state)

    def no_agents(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, '{"result": {"agents": []}}', "")

    hold = clean_hold.HoldContext(no_agents, no_agents, {}, 0.0, False, state)
    assert clean_hold.send_nudge(hold, "", record) == ""
    (sent,) = message_receipts.list_receipts(root=state)
    upsert_record(replace(record, status=status), state)
    later = sent.created_at + 3600

    report = message_stale.check_stale(escalate=False, now=later, root=state)
    assert (report.findings == ()) is closed
    assert message_receipts.load_receipt(sent.id, root=state) == sent

    report = message_stale.check_stale(now=later, root=state)

    kept = message_receipts.load_receipt(sent.id, root=state)
    assert kept is not None
    assert (kept.state == "expired") is closed
    assert (report.escalated == 0) is closed


_REV = "a" * 40


@pytest.mark.parametrize(
    ("receipts", "step"),
    [
        ((), "alpha merged <revision> <evidence>"),
        (("alpha merged",), f"alpha installed {_REV} <evidence>"),
        (("alpha merged", "alpha installed"), f"alpha verified {_REV} <evidence-json>"),
    ],
)
def test_delivered_rollout_handoff_names_the_next_rollout_step(
    tmp_path: Path, receipts: tuple[str, ...], step: str
) -> None:
    folder = tmp_path / "handoffs"
    folder.mkdir()
    entry = {
        "id": "h-live",
        "division": "oversee",
        "title": "Ship",
        "message": "m",
        "created": 1.0,
        "delivered": 1.0,
        "live_hosts": ["alpha"],
        "rollout": [f"{receipt} {_REV} receipt" for receipt in receipts],
    }
    (folder / "oversee.json").write_text(json.dumps([entry]))

    assert wake.scan_stuck_handoffs(tmp_path, now=5000.0) == [
        "handoff: delivered without action for 30m [oversee] h-live — Ship"
        f" (next: agent-ops handoff rollout h-live {step}, or link a run:"
        " agent-ops start <length> <goal> --handoff h-live)"
    ]


def test_rollout_step_names_the_first_host_that_is_not_verified() -> None:
    proof = json.dumps({"host": "alpha", "revision": _REV, "checks": {"active": True}})
    raw = {
        "id": "h-two",
        "division": "oversee",
        "title": "Ship",
        "message": "m",
        "created": 1.0,
        "delivered": 1.0,
        "live_hosts": ["alpha", "beta"],
        "live_checks": ["active"],
        "rollout": [
            f"alpha merged {_REV} receipt",
            f"alpha installed {_REV} receipt",
            f"alpha verified {_REV} {proof}",
            f"beta merged {_REV} receipt",
        ],
    }

    assert handoff_store.clearing_step(raw) == (
        f"next: agent-ops handoff rollout h-two beta installed {_REV} <evidence>"
    )


def test_an_unreadable_handoff_asks_for_repair_not_done() -> None:
    assert handoff_store.clearing_step({"id": "h-bad"}) == (
        "next: repair the damaged handoff record"
    )
