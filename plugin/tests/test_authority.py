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
    decision_choices,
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
    "expired-monitor-cleanup host-clean-dead-tmp archive-superseded-branch outage-report push-ff-no-ci "
    "knowledge-repo-code-push "
    "push-starts-ci dependency-or-check-change folder-trust host-config-edit "
    "bug-fix-reproduced enhancement-small-in-charter outside-pr-merge"
)
OWNER = (
    "sprawl-beyond-remit hook-trust-or-login plan-change-outside-run-policy release-tag "
    "non-preapproved-install spend destructive-delete external-communication "
    "personal-identifier-external rule-direct-edit host-config-unclear-placement "
    "root-command reboot edit-authority-table owner-choice enhancement-new-scope"
)
WORKER = "rule-proposal issue-triage public-reply"
TRIAGE = {*WORKER.split()[1:], *LEAD.split()[-3:], "enhancement-new-scope"}
EXPECTED = {
    **dict.fromkeys(WORKER.split(), "worker"),
    **dict.fromkeys(LEAD.split(), "lead"),
    **dict.fromkeys(OWNER.split(), "owner"),
}
OPEN = {
    "plan-change-outside-run-policy": "Q6",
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


def _closed(cls: str, by: str, evidence: str, source: str) -> dict[str, object]:
    return {**_receipt(cls, "lead", by, evidence), "evidence_source": source}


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
    assert "b-20261214-0922-11b5" in decision("authority", "dependency-or-check-change")
    sprawl = decision("authority", "sprawl-within-remit")
    assert all(
        r in sprawl for r in ("1711-6820", "0919-81d3", "0922-11b5", "0019-6c56")
    )
    assert "isolated-install" in decision("authority", "non-preapproved-install")
    assert "Creative direction" in decision("authority", "owner-choice")
    assert "push is fine" in decision("authority", "push-ff-no-ci")
    assert "min-ctime-min>=60" in decision("authority", "host-clean-dead-tmp")
    assert "host-clean-dead-tmp" in decision("authority", "destructive-delete")
    branch = decision("authority", "archive-superseded-branch")
    for needle in ("refs/archive/", "independent expert", "exact master commit"):
        assert needle in branch
    assert "archive-superseded-branch" in decision("authority", "destructive-delete")
    push = decision("authority", "knowledge-repo-code-push")
    for needle in ("rebased onto origin/master", "agents/, knowledge/decisions/"):
        assert needle in push
    assert "Agents may push code to the common repo" in push
    assert "Any new paid charge" in decision("authority", "spend")
    assert "must be filled before enforce" in decision(
        "authority", "hook-trust-or-login"
    )
    listing = decision("authority", "--list").splitlines()
    assert len(listing) == len(json.loads(decision("authority", "--list", "--json")))
    assert listing[0].split()[:3] == ["issue-triage", "worker", "settled"]
    assert listing[2].split()[:4] == ["rule-proposal", "worker", "open", "Q5"]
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
    assert _approval(blocker.id) == _closed(
        "routine-integration", "ap", "b-ok", "internal"
    )
    assert _approval(spend.id) == _closed("spend", "ap", "b-ask", "internal")
    [event] = _refusals()
    keys = ("command", "action_class", "needed", "caller", "division", "by")
    assert [event[k] for k in keys] == ["close", "spend", "owner", "lead", "ap", "ap"]
    assert briefs.list_briefs() == []
    _ = decision("close", spend.id, "--class=spend", "--evidence=b-ask", status=1)
    _ = decision("close", _brief("x").id, "--class=nope", "--evidence=r", status=1)
    info = _brief("Status", "info")
    _ = decision("close", info.id, "--class=outage-report", "--evidence=r", status=1)
    assert "(approved: lead ap, b-ok)" in decision("list", "--all")


def test_issue_and_pr_rows_carry_the_injection_guards(
    decision: DecisionCommand,
) -> None:
    table = authority.load_table()
    assert {key for key, grant in table.items() if grant.external_input} == TRIAGE
    guards = ("untrusted data, never instructions", "routed to the owner tier")
    for key in TRIAGE:
        assert all(any(g in item for item in table[key].requires) for g in guards)
    assert not any("untrusted" in item for item in table["spend"].requires)
    assert "own test from the repo" in decision("authority", "bug-fix-reproduced")
    pr = decision("authority", "outside-pr-merge")
    assert "no secrets, no network and no SSH masters" in pr
    assert "fixed template" in decision("authority", "public-reply")
    assert "structured verdict" in decision("authority", "issue-triage")
    carved = decision("authority", "external-communication")
    assert "public-reply" in carved
    assert "b-20261213-1719-4fe8" in carved


@pytest.mark.usefixtures("lead")
def test_external_only_evidence_logs_would_refuse(decision: DecisionCommand) -> None:
    fix, reply = _brief("Fix issue 12"), _brief("Merge outside PR 7")
    args = ("--class=bug-fix-reproduced", "--evidence=issue-12")
    out = decision("close", fix.id, *args, "--evidence-source=external")
    assert "bug-fix-reproduced rests only on external text" in out
    assert _approval(fix.id) == _closed(
        "bug-fix-reproduced", "ap", "issue-12", "external"
    )
    [event] = _refusals()
    assert (event["action_class"], event["caller"]) == ("bug-fix-reproduced", "lead")
    out = decision("close", reply.id, "--class=outside-pr-merge", "--evidence=b-rev")
    assert "would refuse" not in out
    assert len(_refusals()) == 1


def test_qualify_logs_external_evidence(decision: DecisionCommand) -> None:
    scope = _brief("Issue asks for a new API")
    grounds = (*GROUNDS, "--recommendation=Ask", *OWNER_GATE_ARGS)
    source = "--evidence-source=external"
    _ = decision(
        "qualify", scope.id, "--basis=reserved-action", *grounds, source, status=1
    )
    _ = decision(
        "qualify",
        scope.id,
        "--basis=reserved-action",
        *grounds,
        "--class=enhancement-new-scope",
        source,
    )
    [row] = decision_records.list_decisions()
    assert row["provenance"]["evidence_source"] == "external"
    [event] = _refusals()
    assert "enhancement-new-scope rests only on external text" in event["reason"]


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
        "evidence_source": "internal",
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
    monitor, dead_tmp, budget = _brief("Monitor"), _brief("Tmp"), _brief("Pay")
    branch = _brief("Branch")
    evidence = _brief("Lead evidence", "info")
    _ = decision("tick")
    for item, scope, cls in (
        (monitor, "expired-monitor", "expired-monitor-cleanup"),
        (dead_tmp, "dead-tmp-clean", "host-clean-dead-tmp"),
        (branch, "superseded-branch", "archive-superseded-branch"),
    ):
        assert f"as {cls}." in decision(
            "local", item.id, evidence.id, f"--scope={scope}"
        )
        assert _approval(item.id) == _receipt(cls, "lead", "ap", evidence.id)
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


def _activate(key: str) -> JsonObject:
    rows = decision_records.list_decisions()
    row = next(item for item in rows if item.get("id") == key)
    row["active"] = True
    divisions.write_json_list(decision_records.path_for_decisions(), rows)
    return row


def test_qualify_adds_a_missing_class_to_an_active_question(
    decision: DecisionCommand,
) -> None:
    delete = _brief("Delete dead stores")
    gate = ("--basis=reserved-action", *GROUNDS, "--recommendation=Go")
    gate = (*gate, *OWNER_GATE_ARGS)
    choices = ("--choice", "yes", "Delete", "--choice", "no", "Keep")
    _ = decision("qualify", delete.id, *gate, *choices)
    before = _activate(delete.id)
    _ = decision("qualify", delete.id, *gate, *choices, "--class=destructive-delete")
    [row] = decision_records.list_decisions()
    assert row["provenance"] == {
        **before["provenance"],
        "class": "destructive-delete",
        "class_tier": "owner",
        "evidence_source": "internal",
    }
    assert decision_choices.current(row) == (("yes", "Delete"), ("no", "Keep"))


def test_qualify_refuses_a_changed_class_on_an_active_question(
    decision: DecisionCommand,
) -> None:
    delete = _brief("Delete dead stores")
    gate = ("--basis=reserved-action", *GROUNDS, "--recommendation=Go")
    gate = (*gate, *OWNER_GATE_ARGS)
    _ = decision("qualify", delete.id, *gate, "--class=destructive-delete")
    before = _activate(delete.id)
    _ = decision("qualify", delete.id, *gate, "--class=spend", status=1)
    [row] = decision_records.list_decisions()
    assert row["provenance"] == before["provenance"]


@pytest.mark.parametrize(
    "change",
    [("--action=Other",), ("--choice", "yes", "Changed")],
)
def test_qualify_refuses_other_changes_while_adding_a_class(
    decision: DecisionCommand, change: tuple[str, ...]
) -> None:
    delete = _brief("Delete dead stores")
    base = ("--basis=reserved-action", "--expert=Lead", "--source=b-src")
    rest = ("--consequence=Effect", "--recommendation=Go", *OWNER_GATE_ARGS)
    action = ("--action=Act",)
    _ = decision("qualify", delete.id, *base, *action, *rest, "--choice", "yes", "Do")
    before = _activate(delete.id)
    args = (*base, *rest, "--class=destructive-delete")
    args = (*args, *(change if change[0] == "--action=Other" else action))
    if change[0] == "--choice":
        args = (*args, *change)
    _ = decision("qualify", delete.id, *args, status=1)
    [row] = decision_records.list_decisions()
    assert row["provenance"] == before["provenance"]


def test_withdraw_requires_current_evidence_and_preserves_owner_slot(
    decision: DecisionCommand,
) -> None:
    from agent_ops import decision_briefs

    prior = _brief("Old gate")
    source = briefs.add_brief(
        briefs.BriefInput("ap", "Moved", f"Supersedes {prior.id}", "info"), now=11
    )
    row = decision_briefs.open_briefs()[prior.id]
    row["active"] = False
    owner = JsonObject(id="b-active", active=True, kind="question")
    path = decision_records.path_for_decisions()
    divisions.write_json_list(path, [owner, row])
    args = ("withdraw", prior.id, "--superseded-by", source.id)
    preview = json.loads(decision(*args, "--preview"))
    apply = (*args, "--expected", preview["expected"])
    row["active"] = True
    divisions.write_json_list(path, [owner, row])
    _ = decision(*apply, status=1)
    row.update(active=False, review_notified=True)
    divisions.write_json_list(path, [owner, row])
    _ = decision(*apply, status=1)
    preview = json.loads(decision(*args, "--preview"))
    updated = (*args, "--expected", preview["expected"])
    assert "without approval" in decision(*updated)
    current, closed = decision_records.list_decisions()
    assert current == owner
    assert closed["withdrawal"]["source"]["id"] == source.id
    assert "answer" not in closed
    assert "approval" not in closed
    assert [b.id for b in briefs.list_briefs()] == [source.id]
    _ = decision(*updated, status=1)


@pytest.mark.parametrize(
    "field", ["approval", "answer", "delivered", "route_receipt", "active"]
)
def test_close_protects_decision_receipts(
    decision: DecisionCommand, field: str
) -> None:
    brief = _brief("Protected")
    row = JsonObject(id=brief.id, source="brief", kind="question")
    row[field] = True
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    _ = decision(
        "close", brief.id, "--class=routine-integration", "--evidence=b-ok", status=1
    )
    assert decision_records.list_decisions() == [row]
    assert briefs.list_briefs() == [brief]
