"""Approval authority table lookups, approval receipts and would-refuse logging."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from _decision_helpers import (
    OWNER_GATE_ARGS,
    DecisionCommand,
    decision_command,
    fake_host,
)
from agent_ops import (
    authority,
    briefs,
    decision_local,
    decision_records,
    divisions,
    garden_scan,
    paths,
)
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from pathlib import Path

LEAD = (
    "routine-integration reversible-work acknowledge-landed-work sprawl-within-remit "
    "expired-monitor-cleanup outage-report push-ff-no-ci push-starts-ci "
    "dependency-or-check-change folder-trust host-config-edit"
)
OWNER = (
    "sprawl-beyond-remit hook-trust-or-login plan-change-outside-run-policy release-tag "
    "spend destructive-delete external-communication personal-identifier-external "
    "rule-direct-edit host-config-unclear-placement root-command reboot "
    "edit-authority-table owner-choice"
)
EXPECTED = {
    "rule-proposal": "worker",
    **dict.fromkeys(LEAD.split(), "lead"),
    **dict.fromkeys(OWNER.split(), "owner"),
}
OPEN = {
    "plan-change-outside-run-policy": "Q6",
    "external-communication": "Q3",
    "rule-direct-edit": "Q5",
    "edit-authority-table": "Q8",
    "rule-proposal": "Q5",
}
GROUNDS = ("--expert=Lead", "--source=b-src", "--action=Act", "--consequence=Effect")
LEAD_ENV = {"AGENT_OPS_DIVISION": "ap", "AGENT_RUNS_MODE": "route"}


@pytest.fixture
def decision(capsys: pytest.CaptureFixture[str]) -> DecisionCommand:
    return decision_command(capsys)


@pytest.fixture
def lead(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in LEAD_ENV.items():
        monkeypatch.setenv(name, value)


def _refusals() -> list[JsonObject]:
    path = paths.events_file()
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    rows = filter(None, map(loads_object, lines))
    return [row for row in rows if row.get("kind") == authority.WOULD_REFUSE]


def _approval(key: str) -> object:
    rows = decision_records.list_decisions()
    return next(row.get("approval") for row in rows if row.get("id") == key)


def _brief(title: str, severity: briefs.Severity = "decision") -> briefs.Brief:
    return briefs.add_brief(briefs.BriefInput("ap", title, title, severity), now=10)


def _receipt(cls: str, tier: str, by: str, evidence: str) -> dict[str, object]:
    return {"class": cls, "tier": tier, "by": by, "evidence": evidence, "at": 100}


def test_table_holds_every_planned_row() -> None:
    table = authority.load_table()
    assert {key: grant.tier for key, grant in table.items()} == EXPECTED
    opened = {k: g.question.split(":")[0] for k, g in table.items() if g.question}
    assert opened == OPEN
    unsourced = [key for key, grant in table.items() if not grant.source]
    assert unsourced == ["hook-trust-or-login"]


def test_malformed_table_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "table.toml"
    row = '[[class]]\nid = "x"\ntier = "lead"\nstatus = "open"\nsource = []\n'
    for text in (row, row.replace("lead", "boss"), row.replace("[]", "[1]"), ""):
        _ = path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=r"row|strings|unique"):
            _ = authority.load_table(path)


@pytest.mark.parametrize(("cls", "tier"), sorted(EXPECTED.items()))
def test_each_row_lookup(decision: DecisionCommand, cls: str, tier: str) -> None:
    row = json.loads(decision("authority", cls, "--json"))
    status = "open" if cls in OPEN else "settled"
    assert (row["id"], row["tier"], row["status"]) == (cls, tier, status)
    assert decision("authority", cls).startswith(f"{cls}: {tier} (")


def test_owner_settled_rows_carry_their_conditions(decision: DecisionCommand) -> None:
    ci = decision("authority", "push-starts-ci")
    for needle in ("local Windows VM", "local Mac simulator", "public CI is needed"):
        assert needle in ci
    assert "expert reviewer" in decision("authority", "dependency-or-check-change")
    assert "b-20261213-1711-6820" in decision("authority", "sprawl-within-remit")
    assert "Any new paid charge" in decision("authority", "spend")
    assert "must be filled before enforce" in decision(
        "authority", "hook-trust-or-login"
    )
    listing = decision("authority", "--list").splitlines()
    assert len(listing) == len(json.loads(decision("authority", "--list", "--json")))
    assert listing[0].split()[:4] == ["rule-proposal", "worker", "open", "Q5"]
    assert listing[-1].split()[:3] == ["sprawl-beyond-remit", "owner", "settled"]
    _ = decision("authority", "no-such-class", status=1)
    _ = decision("authority", status=1)


def test_caller_tier_is_never_owner() -> None:
    dispatched = {**LEAD_ENV, "AGENT_OPS_DISPATCH_ID": "d-1"}
    assert authority.caller(dispatched, desk=True) == ("worker", "d-1")
    assert authority.caller(LEAD_ENV, desk=False, owner_division="ap") == ("lead", "ap")
    other = authority.caller(LEAD_ENV, desk=True, owner_division="sys")
    assert other == ("staff", "oversee")
    assert authority.caller({}, desk=False) == ("worker", "unknown")


@pytest.mark.usefixtures("lead")
def test_close_records_receipt_and_logs_would_refuse(decision: DecisionCommand) -> None:
    blocker, spend = _brief("Merge stuck", "blocker"), _brief("Buy CI minutes")
    out = decision(
        "close", blocker.id, "--class=routine-integration", "--evidence=b-ok"
    )
    assert "approved: lead ap" in out
    assert not _refusals()
    out = decision("close", spend.id, "--class=spend", "--evidence=b-ask")
    assert "would refuse this: spend needs owner approval; caller is lead" in out
    assert _approval(blocker.id) == _receipt(
        "routine-integration", "lead", "ap", "b-ok"
    )
    assert _approval(spend.id) == _receipt("spend", "lead", "ap", "b-ask")
    [event] = _refusals()
    keys = ("command", "action_class", "needed", "caller", "division", "by")
    assert [event[k] for k in keys] == ["close", "spend", "owner", "lead", "ap", "ap"]
    assert briefs.list_briefs() == []
    _ = decision("close", spend.id, "--class=spend", "--evidence=b-ask", status=1)
    _ = decision("close", _brief("x").id, "--class=nope", "--evidence=r", status=1)
    info = _brief("Status", "info")
    _ = decision("close", info.id, "--class=outage-report", "--evidence=r", status=1)
    assert "(approved: lead ap, b-ok)" in decision("list", "--all")


@pytest.mark.usefixtures("lead")
def test_owner_answer_lets_a_lead_close_an_owner_class(
    decision: DecisionCommand,
) -> None:
    answered = JsonObject(id="d-owner", kind="question", answer="Buy them")
    divisions.write_json_list(decision_records.path_for_decisions(), [answered])
    spend = _brief("Buy CI minutes")
    _ = decision("close", spend.id, "--class=spend", "--evidence=d-owner")
    assert not _refusals()


def test_qualify_stores_class_and_answer_records_owner_receipt(
    decision: DecisionCommand,
) -> None:
    choice, spend = _brief("Pick a direction"), _brief("Buy CI minutes")
    grounds = (*GROUNDS, "--recommendation=Do it")
    out = decision(
        "qualify", choice.id, "--basis=owner-choice", *grounds, "--class=spend"
    )
    assert "basis owner-choice needs class owner-choice, not spend" in out
    [row] = decision_records.list_decisions()
    assert row["provenance"] == {
        "expert": "Lead",
        "basis": "owner-choice",
        "source": "b-src",
        "action": "Act",
        "consequence": "Effect",
        "recommendation": "Do it",
        "class": "spend",
        "class_tier": "owner",
    }
    [event] = _refusals()
    assert [event[k] for k in ("command", "caller", "division")] == [
        "qualify",
        "staff",
        "ap",
    ]
    owner_gate = ("--basis=reserved-action", *grounds, *OWNER_GATE_ARGS)
    _ = decision("qualify", spend.id, *owner_gate, "--class=spend")
    _ = decision("qualify", spend.id, *owner_gate, "--class=nope", status=1)
    assert len(_refusals()) == 1
    _ = decision("answer", spend.id, "Yes, buy them", "--evidence=owner-ruling")
    assert _approval(spend.id) == _receipt("spend", "owner", "owner", "owner-ruling")


def test_local_records_default_class_receipt(
    monkeypatch: pytest.MonkeyPatch, decision: DecisionCommand
) -> None:
    fake_host(monkeypatch).panes = {}
    monkeypatch.setattr(decision_local, "_verified", lambda *_a: True)
    monitor, budget = _brief("End expired monitor"), _brief("Pay for a run")
    evidence = _brief("Lead evidence", "info")
    _ = decision("tick")
    out = decision("local", monitor.id, evidence.id, "--scope=expired-monitor")
    assert "as expired-monitor-cleanup." in out
    expected = _receipt("expired-monitor-cleanup", "lead", "ap", evidence.id)
    assert _approval(monitor.id) == expected
    assert not _refusals()
    _ = decision("local", budget.id, evidence.id, "--scope=x", "--class=spend")
    assert [event["needed"] for event in _refusals()] == ["owner"]


def test_garden_counts_would_refuse_by_tier_per_division(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    kind = authority.WOULD_REFUSE
    rows = [
        {"ts": 4000, "kind": kind, "needed": "owner", "division": "ap"},
        {"ts": 4500, "kind": kind, "needed": "owner", "division": "ap"},
        {"ts": 4500, "kind": kind, "needed": "lead", "division": "ap"},
        {"ts": 4500, "kind": kind, "needed": "owner", "division": "general"},
        {"ts": 10, "kind": kind, "needed": "owner", "division": "ap"},
        {"ts": 4500, "kind": "hook-error"},
    ]
    _ = events.write_text("\n".join(map(json.dumps, rows)) + "\n", encoding="utf-8")
    assert garden_scan.scan_events(events, 1400) == [
        f"events: {kind} [ap] needs owner x2",
        f"events: {kind} [ap] needs lead x1",
        f"events: {kind} [general] needs owner x1",
        "events: hook-error x1",
    ]
