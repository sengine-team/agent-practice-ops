"""Tests for the deterministic division handoff queue and T0 delivery."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, override

import pytest
from agent_ops import (
    briefs,
    cli,
    cli_divisions,
    decision_owner,
    decision_routes,
    divisions,
    handoff_identity,
    handoffs,
    handoffs_deliver,
    handoffs_orders,
)
from agent_ops.commands import CommandResult
from agent_ops.decision_dialog import identify
from agent_ops.declare import make_run
from agent_ops.jsontypes import JsonObject
from agent_ops.runs import create_run, load_run, locked_run

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.declare import Run


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [("bede-title", "standard-ebooks"), ("oversee", "oversee")],
)
def test_question_review_uses_current_repo_owner_for_standalone_dispatch(
    tmp_path: Path, recorded: str, expected: str
) -> None:
    repo = tmp_path / "se-books" / "bede-title"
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
    ],
)
def test_decision_handoff_uses_live_leader_when_division_env_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    division: str,
    workspace_label: str,
    caller_pane: str,
    caller_division: str,
    worker: bool,
    expected: int,
) -> None:
    cfg = tmp_path / "config" / "agent-ops"
    cfg.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent))
    _ = (cfg / "config.toml").write_text('[divisions.public-domain]\nshort = "pd"\n')
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t2")
    monkeypatch.setenv("HERDR_PANE_ID", caller_pane)
    monkeypatch.setenv("AGENT_OPS_DIVISION", caller_division)
    if worker:
        monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "worker")

    leader_name = "oversee" if workspace_label == "oversee" else "ovr-pd"

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["agent", "list"]:
            result = {
                "agents": [
                    {
                        "workspace_id": "w1",
                        "tab_id": "w1:t2",
                        "pane_id": "w1:p2",
                        "name": leader_name,
                    }
                ]
            }
        else:
            assert list(args) == ["workspace", "get", "w1"]
            result = {"workspace": {"workspace_id": "w1", "label": workspace_label}}
        return CommandResult(0, json.dumps({"result": result}))

    monkeypatch.setattr(handoff_identity, "make_runner", lambda *_a, **_kw: herdr)
    item = handoffs.add_handoff(
        handoffs.HandoffInput(division, "Decision recovery", "Verify the recovery"),
        receipt="h-b-resume-proof",
    )

    assert cli.main(["handoff", "done", item.id]) == expected
    updated = handoffs.find_handoff(item.id)
    assert updated is not None
    assert (updated.done is not None) == (expected == 0)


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

    def fake_herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        if cmd[:2] == ["agent", "list"]:
            payload = {
                "result": {"agents": [{"name": "ovr-pd", "agent_status": "idle"}]}
            }
            return CommandResult(0, json.dumps(payload), "")
        sent_calls.append(cmd)
        return CommandResult(0, "sent", "")

    def fake_ops(_args: Sequence[str]) -> CommandResult:
        return CommandResult(0, "", "")

    first_batch, failed = handoffs_deliver.deliver_pending(
        now=1010.0, herdr=fake_herdr, ops_runner=fake_ops
    )
    assert failed == []
    assert [h.id for h in first_batch] == [queued.id]
    assert len(sent_calls) == 1
    assert sent_calls[0][:3] == ["agent", "prompt", "ovr-pd"]
    assert sent_calls[0][3].startswith("Read ")
    assert sent_calls[0][3].endswith("wake-ovr-pd.md and follow it.")
    wake_body = (
        tmp_path / "state" / "agent-ops" / "prompts" / "wake-ovr-pd.md"
    ).read_text(encoding="utf-8")
    assert "ask_question" in wake_body
    assert "AskUserQuestion" in wake_body
    assert handoffs_deliver.deliver_pending(
        now=1020.0, herdr=fake_herdr, ops_runner=fake_ops
    ) == ([], [])
    completed = handoffs.mark_done(queued.id, now=1030.0)
    assert completed is not None
    assert completed.done == 1030.0
    assert handoffs.list_handoffs() == []


def test_handoff_deliver_defers_cleanly_when_working_or_blocked(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # type: ignore[attr-defined]
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    queued = handoffs.add_handoff(
        handoffs.HandoffInput(division="ops", title="Triage", message="Check CI"),
        now=2000.0,
    )
    for status in ("working", "blocked"):

        def busy_herdr(args: Sequence[str], st: str = status) -> CommandResult:
            if list(args[:2]) == ["agent", "list"]:
                payload = {
                    "result": {"agents": [{"name": "ovr-ops", "agent_status": st}]}
                }
                return CommandResult(0, json.dumps(payload), "")
            return CommandResult(0, "", "")

        delivered, failed = handoffs_deliver.deliver_pending(
            now=2010.0, herdr=busy_herdr
        )
        assert delivered == []
        assert failed == []
        still_pending = handoffs.list_handoffs("ops")
        assert [h.id for h in still_pending] == [queued.id]
        assert still_pending[0].delivered is None

    def broken_herdr(_args: Sequence[str]) -> CommandResult:
        return CommandResult(1, "", "down")

    delivered_err, failed_err = handoffs_deliver.deliver_pending(
        now=2020.0, herdr=broken_herdr
    )
    assert delivered_err == []
    assert failed_err == ["ops"]

    ops_calls: list[list[str]] = []
    herdr_calls: list[list[str]] = []

    def sleeping_herdr(args: Sequence[str]) -> CommandResult:
        herdr_calls.append(list(args))
        return CommandResult(0, json.dumps({"result": {"agents": []}}), "")

    def start_ops(args: Sequence[str]) -> CommandResult:
        ops_calls.append(list(args))
        return CommandResult(0, "started", "")

    started, failed_start = handoffs_deliver.deliver_pending(
        now=2030.0, herdr=sleeping_herdr, ops_runner=start_ops
    )
    assert failed_start == []
    assert [h.id for h in started] == [queued.id]
    assert ops_calls == [["oversee", "ops"]]
    assert herdr_calls == [["agent", "list"]]


# ------------------------------------------------------------ standing build orders

DAY = 1_800_000_000.0


class _Transport:
    """Fake wake transport with one leader in a fixed Herdr status."""

    def __init__(self, status: str = "idle") -> None:
        self.status = status
        self.prompts: list[str] = []

    def list_agents(self) -> list[JsonObject] | None:
        return [{"name": "ovr-pd", "agent_status": self.status}]

    def start_oversee(self, division: str | None) -> CommandResult:
        return CommandResult(0, str(division), "")

    def prompt_agent(self, agent: str, pointer: str) -> CommandResult:
        self.prompts.append(f"{agent}:{pointer}")
        return CommandResult(0, "sent", "")


@pytest.fixture
def standing_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("AGENT_OPS_DISPATCH_ID", "AGENT_RUNS_UNIT", "AGENT_OPS_MODE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("AGENT_RUNS_MODE", raising=False)
    monkeypatch.delenv("AGENT_OPS_STATE_DIR", raising=False)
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
    assert (
        cli.main(
            ["handoff", "add", "pd", "Inbox", "Synthetic", "--inbox", "--run", "8h"]
        )
        == 0
    )
    (item,) = handoffs.list_handoffs()
    legacy = handoffs.add_handoff(handoffs.HandoffInput("pd", "Legacy", "Synthetic"))
    assert handoffs.read_handoffs(handoffs.division_file("pdomain")) == [legacy]
    capsys.readouterr()

    for _attempt in range(2):
        assert (
            cli.main(["handoff", "list", "--inbox", "--division", "pd", "--json"]) == 0
        )
        rows = json.loads(capsys.readouterr().out)["handoffs"]
        assert [row["id"] for row in rows] == [item.id]
        assert rows[0]["delivered"] is None

    transport = _Transport()
    sent, failed = handoffs_deliver.deliver_pending(transport=transport)
    assert not failed
    assert [entry.id for entry in sent] == [legacy.id]
    assert len(transport.prompts) == 1
    assert handoffs.find_handoff(item.id) == item

    monkeypatch.setenv("AGENT_OPS_DIVISION", "other")
    assert cli.main(["handoff", "ack", item.id]) == 1
    monkeypatch.setenv("AGENT_OPS_DIVISION", "pdomain")
    assert cli.main(["handoff", "ack", legacy.id]) == 1
    assert cli.main(["handoff", "ack", item.id.upper()]) == 1
    capsys.readouterr()
    assert cli.main(["handoff", "ack", item.id]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["id"] == item.id
    assert first["delivered"] is not None
    assert first["done"] is None
    assert cli.main(["handoff", "ack", item.id]) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert cli.main(["handoff", "list", "--inbox", "--division", "pd", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"handoffs": []}
    assert handoffs_deliver.remind_standing(
        now=first["delivered"] + 24 * 3600, transport=transport
    ) == ([], [])
    assert len(transport.prompts) == 1
    assert cli.main(["handoff", "done", item.id]) == 0
    assert cli.main(["handoff", "ack", item.id]) == 0
    completed = handoffs.find_handoff(item.id)
    assert completed is not None
    assert completed.done is not None
    assert completed.delivered == first["delivered"]
    assert item.id not in (standing_env / "prompts" / "wake-ovr-pd.md").read_text()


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
    assert (row["short"], row["workspace"], row["status"]) == (
        "oversee",
        "oversee",
        "live (w1/w1:p2)",
    )
    ack = ["handoff", "ack", item.id]
    monkeypatch.setenv("AGENT_OPS_DIVISION", "oversee")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p3")
    assert cli.main(ack, now=100) == 1
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t3")
    assert cli.main(ack, now=101) == 1
    monkeypatch.setenv("HERDR_TAB_ID", "w1:t2")
    workspace_label = "oversee-runs"
    assert roster()["status"] == "stopped"
    assert cli.main(ack, now=102) == 1
    workspace_label = "oversee"
    agents.append({**desk, "pane_id": "w1:p3"})
    assert roster()["status"] == "stopped"
    assert cli.main(ack, now=103) == 1
    agents.pop(0)
    assert roster()["status"] == "live (w1/w1:p3)"
    assert cli.main(ack, now=104) == 1

    monkeypatch.delenv("AGENT_OPS_DIVISION")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p3")
    for now in (105, 106):
        assert cli.main(ack, now=now) == 0
        receipt = json.loads(capsys.readouterr().out)
        assert receipt["delivered"] == 105
        assert receipt["done"] is None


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
    transport = _Transport()
    failed = ["pdomain"] if legacy_delivered is None else []
    assert handoffs_deliver.deliver_pending(transport=transport) == ([], failed)
    assert transport.prompts == []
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


def _wake_body(state: Path) -> str:
    return (state / "prompts" / "wake-ovr-pd.md").read_text(encoding="utf-8")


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


def test_standing_order_delivery_names_the_linked_start_command(
    standing_env: Path,
) -> None:
    order = _standing()
    xport = _Transport()
    sent, failed = handoffs_deliver.deliver_pending(now=DAY + 10, transport=xport)
    assert (failed, [h.id for h in sent]) == ([], [order.id])
    body = _wake_body(standing_env)
    assert "agent-ops start 8h --title 'Keep building'" in body
    assert f"--tick --handoff {order.id}" in body
    assert f"agent-ops handoff done {order.id}" in body
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert (stored.run_length, stored.runs, stored.reminders) == ("8h", (), 0)


def test_plain_handoff_is_never_reminded(standing_env: Path) -> None:
    plain = handoffs.add_handoff(
        handoffs.HandoffInput(division="pd", title="Once", message="One round"),
        now=DAY,
    )
    xport = _Transport()
    _ = handoffs_deliver.deliver_pending(now=DAY + 10, transport=xport)
    assert "--handoff" not in _wake_body(standing_env)
    reminded, _ = handoffs_deliver.remind_standing(now=DAY + 99_999, transport=xport)
    assert reminded == []
    stored = handoffs.find_handoff(plain.id)
    assert stored is not None
    assert (stored.reminded, stored.reminders) == (None, 0)


def test_reminders_wait_then_repeat_then_stall(standing_env: Path) -> None:
    order = _standing()
    xport = _Transport()
    _ = handoffs_deliver.deliver_pending(now=DAY, transport=xport)
    early = DAY + handoffs_orders.REMIND_AFTER_S - 1
    assert handoffs_deliver.remind_standing(now=early, transport=xport) == ([], [])
    moments = [DAY + handoffs_orders.REMIND_AFTER_S * n for n in (1, 2, 3, 4, 5)]
    counts: list[int] = []
    for moment in moments:
        reminded, failed = handoffs_deliver.remind_standing(now=moment, transport=xport)
        assert failed == []
        counts.append(len(reminded))
    assert counts == [1, 1, 1, 0, 0]
    assert len(xport.prompts) == 1 + handoffs_orders.MAX_REMINDERS
    assert "reminder 3 of 3" in _wake_body(standing_env)
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert stored.reminders == handoffs_orders.MAX_REMINDERS
    assert handoffs_orders.stalled(stored)
    stall_briefs = briefs.list_briefs("pdomain")
    assert [b.severity for b in stall_briefs] == ["blocker"]
    assert order.id in stall_briefs[0].summary
    run = _linked_run(order.id, hours=1.0)
    relinked = handoffs.find_handoff(order.id)
    assert relinked is not None
    assert (relinked.reminders, handoffs_orders.stalled(relinked)) == (0, False)
    after_run = DAY + 2 * 3600 + handoffs_orders.REMIND_AFTER_S * 5
    resumed, _ = handoffs_deliver.remind_standing(now=after_run, transport=xport)
    assert [h.id for h in resumed] == [order.id]
    assert run.id in _wake_body(standing_env)
    assert len(briefs.list_briefs("pdomain")) == 1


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
        },
        {**base, "id": "h-mixed", "run_length": "8h", "runs": ["r-1", 2]},
    ]
    _ = (folder / "pdomain.json").write_text(json.dumps(rows), encoding="utf-8")
    loaded = {h.id: h for h in handoffs.list_handoffs()}
    for hid in ("h-legacy", "h-bad"):
        item = loaded[hid]
        assert (item.standing, item.runs, item.reminded, item.reminders) == (
            False,
            (),
            None,
            0,
        )
    assert loaded["h-mixed"].runs == ("r-1",)
    assert loaded["h-mixed"].standing


class _LinkingTransport(_Transport):
    """Leader that links a run to the order while the reminder is being sent."""

    def __init__(self, hid: str) -> None:
        super().__init__()
        self.hid = hid

    @override
    def prompt_agent(self, agent: str, pointer: str) -> CommandResult:
        _ = handoffs.link_run(self.hid, "r-20990101-0000-abcd")
        return super().prompt_agent(agent, pointer)


def test_reminder_is_not_counted_when_the_order_changed_meanwhile(
    standing_env: Path,
) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY, transport=_Transport())
    later = DAY + handoffs_orders.REMIND_AFTER_S
    reminded, _ = handoffs_deliver.remind_standing(
        now=later, transport=_LinkingTransport(order.id)
    )
    assert [h.id for h in reminded] == [order.id]
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert (stored.runs, stored.reminded, stored.reminders) == (
        ("r-20990101-0000-abcd",),
        None,
        0,
    )


def test_active_run_silences_reminders_and_its_end_wakes_the_leader(
    standing_env: Path,
) -> None:
    order = _standing()
    xport = _Transport()
    _ = handoffs_deliver.deliver_pending(now=DAY, transport=xport)
    run = _linked_run(order.id, hours=4.0)
    during = DAY + 2 * 3600
    assert handoffs_deliver.remind_standing(now=during, transport=xport) == ([], [])
    with locked_run(run.id) as record:
        assert record is not None
        record.status = "ended"
    ended_at = DAY + 3 * 3600
    reminded, _ = handoffs_deliver.remind_standing(now=ended_at, transport=xport)
    assert [h.id for h in reminded] == [order.id]
    assert run.id in _wake_body(standing_env)
    again, _ = handoffs_deliver.remind_standing(now=ended_at + 60, transport=xport)
    assert again == []


def test_past_deadline_run_counts_as_inactive(standing_env: Path) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY, transport=_Transport())
    run = _linked_run(order.id, hours=1.0)
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert handoffs_orders.active_run(stored, DAY + 600, load_run) == run.id
    assert handoffs_orders.active_run(stored, DAY + 2 * 3600, load_run) is None


def test_busy_leader_is_not_counted_and_done_order_stops(standing_env: Path) -> None:
    order = _standing()
    _ = handoffs_deliver.deliver_pending(now=DAY, transport=_Transport())
    later = DAY + handoffs_orders.REMIND_AFTER_S
    busy = _Transport("working")
    assert handoffs_deliver.remind_standing(now=later, transport=busy) == ([], [])
    stored = handoffs.find_handoff(order.id)
    assert stored is not None
    assert stored.reminders == 0
    _ = handoffs.mark_done(order.id, now=later + 1)
    idle = _Transport()
    assert handoffs_deliver.remind_standing(now=later + 9999, transport=idle) == (
        [],
        [],
    )
    assert idle.prompts == []


def test_handoff_add_run_flag_validates_and_lists(
    standing_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
