"""Tests for the deterministic division handoff queue and T0 delivery."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    cli_divisions,
    decision_owner,
    decision_routes,
    divisions,
    handoff_identity,
    handoff_reminders,
    handoffs,
    handoffs_deliver,
    handoffs_orders,
    wake,
)
from agent_ops.commands import CommandResult
from agent_ops.decision_dialog import identify
from agent_ops.declare import make_run
from agent_ops.jsontypes import JsonObject
from agent_ops.runs import create_run, load_run

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.declare import Run


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [("bede-title", "standard-ebooks"), ("oversee", "oversee")],
)
@pytest.mark.parametrize("prefix", ["", "release", "dispatch"])
def test_question_review_uses_current_repo_owner_for_standalone_dispatch(
    tmp_path: Path, recorded: str, expected: str, prefix: str
) -> None:
    scratch_name = f"{prefix}-d-20261214-0125-4f65" if prefix else "scratch"
    repo = tmp_path / scratch_name / "se-books" / "bede-title"
    dispatch = divisions.state_path() / "dispatches" / "d-20261211-0107-4a0e.json"
    dispatch.parent.mkdir(parents=True)
    dispatch.write_text(
        json.dumps({"pane": "wQ2:p2", "division": recorded, "repo": str(repo)})
    )
    config = {"standard-ebooks": divisions.Division("standard-ebooks", repos=(repo,))}
    pane = JsonObject(
        cwd=str(repo / ".worktrees" / f"dispatch-{dispatch.stem}"), pane_id="wQ2:p2"
    )
    owner = decision_owner.metadata_owner(pane, JsonObject(), config)
    dialog = identify(pane, owner, "Enter to select")
    row = JsonObject(id=dialog.id, pane=dialog.pane, division=owner, kind=dialog.kind)
    decision_routes.route_dialog(row, {}, 100)
    decision_routes.route_dialog(row, {}, 101)
    (receipt,) = handoffs.list_handoffs()
    assert (receipt.division, receipt.id) == (expected, f"h-{dialog.id}-review")


@pytest.mark.parametrize(
    (
        "division",
        "workspace_label",
        "caller_pane",
        "caller_division",
        "worker",
        "expected",
    ),
    [
        ("public-domain", "pd:ovr", "w1:p2", "", False, 0),
        ("public-domain", "ovr:pd", "w1:p2", "", False, 0),
        ("public-domain", "pd:ovr", "w1:p3", "", False, 1),
        ("public-domain", "pd:ao", "w1:p2", "", False, 1),
        ("public-domain", "pd:ovr", "w1:p2", "", True, 1),
        ("public-domain", "pd:ovr", "w1:p2", "other", False, 1),
        ("public-domain", "pd:ovr", "", "public-domain", False, 0),
        ("oversee", "pd:ovr", "w1:p2", "", False, 1),
        ("oversee", "oversee", "w1:p2", "", False, 0),
        ("oversee", "oversee", "", "", False, 1),
        ("agent:public:ovr", "public:ovr", "w1:p2", "", False, 0),
        ("public:ovr", "public:ovr", "w1:p2", "", False, 0),
        ("agent:ovr-pd", "public:ovr", "w1:p2", "", False, 0),
        ("agent:ovr:pd", "public:ovr", "w1:p2", "", False, 0),
        ("agent:public:ovr", "other:ovr", "w1:p2", "", False, 1),
        ("agent:public:ovr", "public:ovr", "w1:p3", "", False, 1),
        ("agent:ovr-pd", "public:ovr", "w1:p2", "", True, 1),
        ("agent:direct:ovr", "direct:ovr", "w1:p2", "", False, 0),
        ("agent:public-domain", "public:ovr", "w1:p2", "", False, 0),
        ("agent:public-domain", "other:ovr", "w1:p2", "", False, 1),
    ],
)
def test_handoff_uses_live_leader_when_division_env_is_missing(
    standing_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    division: str,
    workspace_label: str,
    caller_pane: str,
    caller_division: str,
    worker: bool,
    expected: int,
) -> None:
    _ = divisions.config_path().write_text(
        '[divisions.public-domain]\nshort = "pd"\nworkspace_prefix = "public"\n'
        '[divisions.other]\nshort = "ovr-pd"\n'
    )
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t2")
    monkeypatch.setenv("HERDR_PANE_ID", caller_pane)
    monkeypatch.setenv("AGENT_OPS_DIVISION", caller_division)
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "worker" if worker else "")

    desk = {
        "workspace_id": "w1",
        "tab_id": "w1:t2",
        "pane_id": "w1:p2",
        "name": "ovr-pd",
    }
    if workspace_label in {"oversee", "direct:ovr"}:
        desk["name"] = workspace_label

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["agent", "list"]:
            result = {"agents": [desk]}
        else:
            assert list(args) == ["workspace", "get", "w1"]
            result = {"workspace": {"workspace_id": "w1", "label": workspace_label}}
        return CommandResult(0, json.dumps({"result": result}))

    monkeypatch.setattr(handoff_identity, "make_runner", lambda *_a, **_kw: herdr)
    inbox = ":" in division
    item = handoffs.Handoff(division, "T", "M", id="h-b-1", created=100.0, inbox=inbox)
    handoffs.write_handoffs(handoffs.division_file(division, inbox=inbox), [item])

    assert cli.main(["handoff", "ack" if inbox else "done", item.id]) == expected
    updated = handoffs.find_handoff(item.id)
    assert updated is not None
    receipt = updated.delivered if inbox else updated.done
    assert (receipt is not None) == (expected == 0)
    if inbox and expected:
        events = standing_env / "events.jsonl"
        assert events.is_file()
        logged = events.read_text()
        assert "handoff-ack-refused" in logged
        assert item.id in logged
        assert division in logged


def test_handoff_queue_deliver_once_and_done(
    standing_env: Path, recorder: _WakeRecorder
) -> None:
    inp = handoffs.HandoffInput
    queued = handoffs.add_handoff(
        inp("pd", "Check mirror", "Verify lag", "pdomain-data"), now=1000.0
    )
    assert queued.division == "pdomain"
    first_batch, failed = handoffs_deliver.deliver_pending(now=1010.0)
    assert (failed, [h.id for h in first_batch]) == ([], [queued.id])
    [(target, wake_body)] = recorder.messages
    assert (target, "ask_question" in wake_body, "AskUserQuestion" in wake_body) == (
        "ovr-pd",
        True,
        True,
    )
    assert handoffs_deliver.deliver_pending(now=1020.0) == ([], [])
    completed = handoffs.mark_done(queued.id, now=1030.0)
    messages = handoffs.list_handoffs("pdomain", inbox=True)
    assert (completed.done if completed else None, len(messages)) == (1030.0, 1)
    assert messages[0].message.startswith("New handoff queued")
    orphan = handoffs.add_handoff(inp("ap", "Stale", "Old alias"), now=1040.0)
    delivered, failed = handoffs_deliver.deliver_pending(now=1050.0)
    assert (failed, [h.id for h in delivered]) == ([], [orphan.id])
    ap_state = (
        wake.pointer_mark("ap").exists(),
        handoffs.list_handoffs("ap", inbox=True),
    )
    assert ap_state == (False, [])
    mail = handoffs.list_handoffs("oversee", inbox=True)
    assert f"Unreceivable division `ap` handoff {orphan.id}:" in mail[0].message
    assert wake.pointer_mark("oversee").with_suffix(".oversee-owed").is_file()
    assert handoffs_deliver.acknowledge_receipt(orphan, now=1060.0) == orphan
    assert getattr(handoffs.find_handoff(mail[0].id), "delivered", None) == 1060.0


def test_handoff_delivery_queues_out_of_band_messages_without_herdr_input(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    for offset, status in enumerate(("idle", "working", "drafting", "blocked")):
        queued = handoffs.add_handoff(
            handoffs.HandoffInput("ops", f"Triage {status}", "Check CI"),
            now=2000.0 + offset,
        )

        def unused_herdr(_args: Sequence[str]) -> CommandResult:
            raise AssertionError("Herdr should not run")

        delivered, failed = handoffs_deliver.deliver_pending(
            now=2010.0 + offset, herdr=unused_herdr
        )
        stored = handoffs.find_handoff(queued.id)
        messages = handoffs.list_handoffs("ops", inbox=True)
        assert ([item.id for item in delivered], failed) == ([queued.id], [])
        assert (stored.delivered if stored else None, len(messages)) == (
            2010.0 + offset,
            offset + 1,
        )
        assert messages[-1].message.startswith("New handoff queued")


# ------------------------------------------------------------ standing build orders

DAY = 1_800_000_000.0


class _WakeRecorder:
    """Simulate wake outcomes for handoff receipt and reminder bookkeeping."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.outcome: wake.WakeOutcome = "queued"
        self.messages: list[tuple[str, str]] = []
        self.link_handoff = ""
        self._queue = wake.wake_agent
        monkeypatch.setattr(wake, "wake_agent", self.deliver)

    def deliver(self, agent: str, body: str, **_kwargs: object) -> wake.WakeResult:
        self.messages.append((agent, body))
        if self.outcome == "queued":
            result = self._queue(agent, body, **_kwargs)
        else:
            result = wake.WakeResult(self.outcome, agent)
        if self.link_handoff:
            _ = handoffs.link_run(self.link_handoff, "r-20990101-0000-abcd")
        return result

    @property
    def body(self) -> str:
        return self.messages[-1][1]


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _WakeRecorder:
    return _WakeRecorder(monkeypatch)


@pytest.fixture
def standing_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in (
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_RUNS_UNIT",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_MODE",
        "AGENT_OPS_STATE_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cfg_dir = tmp_path / "config" / "agent-ops"
    cfg_dir.mkdir(parents=True)
    _ = (cfg_dir / "config.toml").write_text(
        '[divisions.pdomain]\nshort = "pd"\n', encoding="utf-8"
    )
    return tmp_path / "state" / "agent-ops"


def test_inbox_handoff_lifecycle(
    standing_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AGENT_OPS_DIVISION", "pdomain")
    add_cmd = ["handoff", "add", "agent:pd", "Inbox", "Test", "--inbox", "--run", "8h"]
    assert cli.main(add_cmd) == 0
    (item,) = handoffs.list_handoffs()
    legacy = handoffs.add_handoff(handoffs.HandoffInput("pd", "Legacy", "Synthetic"))
    assert handoffs.read_handoffs(handoffs.division_file("pdomain")) == [legacy]
    assert " -> pdomain: Inbox" in capsys.readouterr().out

    list_cmd = ["handoff", "list", "--inbox", "--division", "pd", "--json"]
    for _attempt in range(2):
        assert cli.main(list_cmd) == 0
        rows = json.loads(capsys.readouterr().out)["handoffs"]
        assert [(r["id"], r["delivered"]) for r in rows] == [(item.id, None)]

    recorder = _WakeRecorder(monkeypatch)
    sent, failed = handoffs_deliver.deliver_pending()
    assert (not failed, [e.id for e in sent], len(recorder.messages)) == (
        True,
        [legacy.id],
        1,
    )
    assert handoffs.find_handoff(item.id) == item

    monkeypatch.setenv("AGENT_OPS_DIVISION", "other")
    assert [cli.main(["handoff", "ack", i]) for i in (item.id, legacy.id)] == [1, 1]
    monkeypatch.setenv("AGENT_OPS_DIVISION", "pdomain")
    assert cli.main(["handoff", "ack", item.id.upper()]) == 1
    capsys.readouterr()
    assert cli.main(["handoff", "ack", item.id]) == 0
    first = json.loads(capsys.readouterr().out)
    assert (first["id"], first["done"], bool(first["delivered"])) == (
        item.id,
        None,
        True,
    )
    assert cli.main(["handoff", "ack", item.id]) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert cli.main(list_cmd) == 0
    rows = json.loads(capsys.readouterr().out)["handoffs"]
    assert [row["title"] for row in rows] == ["Message for ovr-pd"]
    later_t = first["delivered"] + 24 * 3600
    assert handoffs_deliver.remind_standing(now=later_t) == ([], [])
    assert len(recorder.messages) == 1
    assert [cli.main(["handoff", c, item.id]) for c in ("done", "ack")] == [0, 0]
    done = handoffs.find_handoff(item.id)
    assert done is not None
    got = (done.done is not None, done.delivered, item.id in recorder.body)
    assert got == (True, first["delivered"], False)


def test_oversee_roster_and_ack_follow_the_singleton_registration(
    standing_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t2")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    workspace_label = "oversee"
    desk = {
        "workspace_id": "w1",
        "tab_id": "w1:t2",
        "pane_id": "w1:p2",
        "name": "oversee",
    }
    agents = [desk]

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["agent", "list"]:
            result = {"agents": agents}
        else:
            assert list(args) == ["workspace", "get", "w1"]
            result = {"workspace": {"workspace_id": "w1", "label": workspace_label}}
        return CommandResult(0, json.dumps({"result": result}))

    monkeypatch.setattr(handoff_identity, "make_runner", lambda *_a, **_kw: herdr)
    monkeypatch.setattr(cli_divisions, "make_runner", lambda *_a, **_kw: herdr)
    item = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", "Inbox", "Test", inbox=True)
    )

    def roster() -> dict[str, str]:
        assert cli.main(["divisions", "--json"]) == 0
        return next(
            row
            for row in json.loads(capsys.readouterr().out)["divisions"]
            if row["name"] == "oversee"
        )

    row = roster()
    want = ("oversee", "oversee", "live (w1/w1:p2)")
    assert (row["short"], row["workspace"], row["status"]) == want
    ack = ["handoff", "ack", item.id]
    monkeypatch.setenv("AGENT_OPS_DIVISION", "oversee")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p3")
    assert cli.main(ack, now=100) == 1
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t3")
    assert cli.main(ack, now=101) == 1
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t2")
    workspace_label = "oversee-runs"
    assert (roster()["status"], cli.main(ack, now=102)) == ("stopped", 1)
    workspace_label = "oversee"
    agents.append({**desk, "pane_id": "w1:p3"})
    assert (roster()["status"], cli.main(ack, now=103)) == ("stopped", 1)
    agents.pop(0)
    assert (roster()["status"], cli.main(ack, now=104)) == ("live (w1/w1:p3)", 1)

    monkeypatch.delenv("AGENT_OPS_DIVISION")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p3")
    for now in (105, 106):
        assert cli.main(ack, now=now) == 0
        receipt = json.loads(capsys.readouterr().out)
        assert (receipt["delivered"], receipt["done"]) == (105, None)


@pytest.mark.parametrize("legacy_delivered", [None, 120.0])
def test_duplicate_id_fails_without_changing_either_queue(
    standing_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    legacy_delivered: float | None,
) -> None:
    monkeypatch.setenv("AGENT_OPS_DIVISION", "pdomain")
    inbox = handoffs.add_handoff(
        handoffs.HandoffInput("pd", "Inbox", "Test", inbox=True), now=100
    )
    legacy_path = handoffs.division_file(inbox.division)
    inbox_path = handoffs.division_file(inbox.division, inbox=True)
    handoffs.write_handoffs(
        legacy_path, [replace(inbox, inbox=False, delivered=legacy_delivered)]
    )
    before = (legacy_path.read_bytes(), inbox_path.read_bytes())
    for action in ("ack", "done"):
        assert cli.main(["handoff", action, inbox.id], now=140) == 1
        assert "Duplicate handoff ID" in capsys.readouterr().err
    recorder = _WakeRecorder(monkeypatch)
    failed = ["pdomain"] if legacy_delivered is None else []
    assert handoffs_deliver.deliver_pending() == ([], failed)
    assert len(recorder.messages) == (1 if legacy_delivered is None else 0)
    assert (legacy_path.read_bytes(), inbox_path.read_bytes()) == before


def _standing(length: str = "8h") -> handoffs.Handoff:
    return handoffs.add_handoff(
        handoffs.HandoffInput(
            division="pd",
            title="Keep building",
            message="Build the list",
            run_length=length,
        ),
        now=DAY,
    )


def _linked_run(hid: str, *, status: str = "running", hours: float = 8.0) -> Run:
    run = make_run(
        goal="build the list",
        hours=hours,
        deadline=DAY + 60 + hours * 3600,
        now=DAY + 60,
    )
    run.status = status
    create_run(run)
    _ = handoffs.link_run(hid, run.id)
    return run


def _herdr_workers(run_id: str = "") -> CommandResult:
    worker = {
        "pane_id": "wR:p1",
        "agent_status": "working",
        "cwd": f"/repo/.worktrees/run-{run_id}-unit",
    }
    rows = [worker] if run_id else []
    return CommandResult(0, json.dumps({"result": {"agents": rows}}))


def test_standing_order_delivery_names_the_linked_start_command(
    standing_env: Path,
    recorder: _WakeRecorder,
) -> None:
    order = _standing()
    sent, failed = handoffs_deliver.deliver_pending(now=DAY + 10)
    assert (failed, [h.id for h in sent]) == ([], [order.id])
    body = recorder.body
    assert "agent-ops start 8h --title 'Keep building'" in body
    assert f"--tick --handoff {order.id}" in body
    assert f"agent-ops handoff done {order.id}" in body
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert (stored.run_length, stored.runs, stored.reminders) == ("8h", (), 0)


def test_plain_handoff_is_never_reminded(
    standing_env: Path, recorder: _WakeRecorder
) -> None:
    plain = handoffs.add_handoff(
        handoffs.HandoffInput(division="pd", title="Once", message="One round"),
        now=DAY,
    )
    _ = handoffs_deliver.deliver_pending(now=DAY + 10)
    assert "agent-ops start" not in recorder.body
    reminded, _ = handoffs_deliver.remind_standing(now=DAY + 99_999)
    assert reminded == []
    stored = handoffs.find_handoff(plain.id)
    assert stored is not None
    assert (stored.reminded, stored.reminders) == (None, 0)


def test_closed_dependency_queues_one_out_of_band_wake_before_fallback(
    standing_env: Path,
) -> None:
    source = handoffs.add_handoff(
        handoffs.HandoffInput("pd", "Investigate", "Collect the receipt"),
        now=DAY,
    )
    follow_up = handoffs.add_handoff(
        handoffs.HandoffInput(
            "pd",
            "Review receipt",
            "Use the dependency receipt to continue work",
            after_handoff=source.id,
        ),
        now=DAY + 1,
    )

    sent, failed = handoffs_deliver.deliver_pending(now=DAY + 2)
    assert (failed, [item.id for item in sent]) == ([], [source.id])
    assert handoffs.find_handoff(follow_up.id) == follow_up

    _ = handoffs.mark_done(source.id, now=DAY + 3)
    sent, failed = handoffs_deliver.deliver_pending(now=DAY + 4)
    assert (failed, [item.id for item in sent]) == ([], [follow_up.id])
    delivered = handoffs.find_handoff(follow_up.id)
    assert delivered is not None
    assert delivered.delivered == DAY + 4
    assert handoffs_deliver.deliver_pending(now=DAY + 5) == ([], [])
    messages = handoffs.list_handoffs("pdomain", inbox=True)
    assert len(messages) == 2
    assert messages[-1].message.startswith("New handoff queued")


def test_initial_delivery_is_the_only_notice_before_stall(
    standing_env: Path, recorder: _WakeRecorder
) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY)
    unlinked_deadline = DAY + 90 * 60
    assert handoffs_deliver.remind_standing(now=unlinked_deadline - 1) == ([], [])
    assert briefs.list_briefs("pdomain") == []
    assert handoffs_deliver.remind_standing(now=unlinked_deadline) == ([], [])
    assert handoffs_deliver.remind_standing(now=unlinked_deadline + 1) == ([], [])
    assert len(recorder.messages) == 1
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert stored.reminders == 0
    assert handoffs_orders.stalled(stored)
    stall_briefs = briefs.list_briefs("pdomain")
    assert [b.severity for b in stall_briefs] == ["blocker"]
    assert order.id in stall_briefs[0].summary
    run = _linked_run(order.id, hours=1.0)
    relinked = handoffs.find_handoff(order.id)
    assert relinked is not None
    assert (relinked.reminders, handoffs_orders.stalled(relinked)) == (0, False)
    after_run = DAY + 2 * 3600 + handoffs_orders.REMIND_AFTER_S * 5
    resumed, _ = handoffs_deliver.remind_standing(
        now=after_run, herdr=lambda _: _herdr_workers()
    )
    assert [h.id for h in resumed] == [order.id]
    assert run.id in recorder.body
    assert len(briefs.list_briefs("pdomain")) == 1
    assert handoffs.link_run(order.id, run.id) == resumed[0]
    linked_deadline = after_run + 60 * 60
    assert handoffs_deliver.remind_standing(
        now=linked_deadline - 1, herdr=lambda _: _herdr_workers()
    ) == ([], [])
    assert len(briefs.list_briefs("pdomain")) == 1
    for moment in (linked_deadline, linked_deadline + 1):
        assert handoffs_deliver.remind_standing(
            now=moment, herdr=lambda _: _herdr_workers()
        ) == ([], [])
        assert len(briefs.list_briefs("pdomain")) == 2
    assert len(recorder.messages) == 2


def test_stale_episode_cannot_file_a_blocker(standing_env: Path) -> None:
    order = _standing()
    delivered, _ = handoffs_deliver.deliver_pending(now=DAY)
    _ = _linked_run(order.id, hours=1.0)
    assert handoff_reminders.escalate_if_notified(delivered[0], DAY + 7200)
    assert briefs.list_briefs("pdomain") == []


def test_legacy_and_malformed_handoff_json_reads_as_plain(standing_env: Path) -> None:
    folder = standing_env / "handoffs"
    folder.mkdir(parents=True)
    base = {"division": "pdomain", "title": "T", "message": "M", "created": DAY}
    rows = [
        {**base, "id": "h-legacy"},
        {
            **base,
            "id": "h-bad",
            "run_length": 8,
            "runs": "r-1",
            "reminded": "soon",
            "reminders": True,
            "priority": [],
        },
        {**base, "id": "h-mixed", "run_length": "8h", "runs": ["r-1", 2]},
    ]
    _ = (folder / "pdomain.json").write_text(json.dumps(rows), encoding="utf-8")
    loaded = {h.id: h for h in handoffs.list_handoffs()}
    for hid in ("h-legacy", "h-bad"):
        it = loaded[hid]
        assert handoffs.normalize_priority(it.priority) == "normal"
        assert (it.standing, it.runs, it.reminded, it.reminders) == (False, (), None, 0)
    assert (loaded["h-mixed"].runs, loaded["h-mixed"].standing) == (("r-1",), True)


def test_reminder_is_not_counted_when_the_order_changed_meanwhile(
    standing_env: Path, recorder: _WakeRecorder
) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY)
    run = _linked_run(order.id, hours=1.0)
    later = DAY + handoffs_orders.REMIND_AFTER_S
    recorder.link_handoff = order.id
    reminded, _ = handoffs_deliver.remind_standing(
        now=later, herdr=lambda _: _herdr_workers()
    )
    assert reminded == []
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    want = ((run.id, "r-20990101-0000-abcd"), None, 0)
    assert (stored.runs, stored.reminded, stored.reminders) == want


def test_live_worker_silences_reminders_and_ledger_only_run_does_not(
    standing_env: Path,
    recorder: _WakeRecorder,
) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY)
    run = _linked_run(order.id, hours=4.0)
    during = DAY + 2 * 3600
    for moment in (during, run.deadline + 60):
        assert handoffs_deliver.remind_standing(
            now=moment, herdr=lambda _: _herdr_workers(run.id)
        ) == ([], [])
    assert handoffs_deliver.remind_standing(
        now=during, herdr=lambda _: CommandResult(1)
    ) == ([], [])
    reminded, _ = handoffs_deliver.remind_standing(
        now=during, herdr=lambda _: _herdr_workers()
    )
    assert [h.id for h in reminded] == [order.id]
    assert run.id in recorder.body


def test_busy_leader_is_not_counted_and_done_order_stops(
    standing_env: Path, recorder: _WakeRecorder
) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY)
    _ = _linked_run(order.id, hours=1.0)
    later = DAY + handoffs_orders.REMIND_AFTER_S
    recorder.outcome = "deferred"
    assert handoffs_deliver.remind_standing(
        now=later, herdr=lambda _: _herdr_workers()
    ) == ([], [])
    stored = handoffs.find_handoff(order.id)
    assert (stored is not None, stored.reminders if stored else -1) == (True, 0)
    _ = handoffs.mark_done(order.id, now=later + 1)
    recorder.messages.clear()
    assert handoffs_deliver.remind_standing(now=later + 9999) == ([], [])
    assert recorder.messages == []


def test_handoff_add_run_flag_validates_and_lists(
    standing_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_q = ("ap", "dispatch:d-1")
    bad_i = (
        "ap",
        "agent:ovr-ap",
        "agent:OVR-ap",
        "agent:ap:ovr",
        "agent:",
        "dispatch:",
    )
    for bad in (*((q,) for q in bad_q), *((q, "--inbox") for q in bad_i)):
        assert cli.main(["handoff", "add", bad[0], "T", "M", *bad[1:]], now=DAY) == 2
        assert "Unknown division" in capsys.readouterr().err
    for ok in (
        ("agent:ao-worker", "--inbox"),
        ("dispatch:d-1", "--inbox"),
        ("oversee",),
    ):
        assert cli.main(["handoff", "add", ok[0], "T", "M", *ok[1:]], now=DAY) == 0
        _ = capsys.readouterr()
    assert cli.main(["handoff", "add", "pd", "T", "M", "--run", "soon"], now=DAY) == 2
    assert "--run 'soon'" in capsys.readouterr().err
    assert cli.main(["handoff", "add", "pd", "T", "M", "--run", "4h30m"], now=DAY) == 0
    assert "standing order, 4h30m runs" in capsys.readouterr().out
    assert cli.main(["handoff", "list"], now=DAY) == 0
    assert "| standing 4h30m: no runs]" in capsys.readouterr().out


def test_start_handoff_links_the_run_and_refuses_unknown_or_done(
    standing_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    order = _standing()
    argv = ["start", "4h", "build the list", "--handoff"]
    assert cli.main([*argv, "h-missing"], now=DAY, cwd="/w") == 2
    assert "No handoff h-missing." in capsys.readouterr().err
    assert cli.main([*argv, order.id], now=DAY, cwd="/w") == 0
    out = capsys.readouterr().out
    assert f"to handoff {order.id}" in out
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert len(stored.runs) == 1
    loaded = load_run(stored.runs[0])
    assert loaded is not None
    assert loaded.goal == "build the list"
    _ = handoffs.mark_done(order.id, now=DAY + 5)
    assert cli.main([*argv, order.id], now=DAY + 6, cwd="/w") == 2
    assert "is done" in capsys.readouterr().err


def test_start_exits_nonzero_when_the_link_fails(
    standing_env: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = _standing()
    monkeypatch.setattr(handoffs, "link_run", lambda _hid, _run: None)
    argv = ["start", "4h", "build the list", "--handoff", order.id]
    assert cli.main(argv, now=DAY, cwd="/w") == 1
    assert "it was not linked" in capsys.readouterr().err
