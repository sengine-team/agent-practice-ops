"""Repeated ticks, desk rotation, and owner answer routing."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from _decision_helpers import (
    OWNER_GATE_ARGS,
    OWNER_GATE_FIELDS,
    DecisionCommand,
    Herdr,
    config_file,
    decision_command,
    fake_host,
)
from agent_ops import (
    briefs,
    cli,
    decision_queue,
    decision_records,
    divisions,
    garden_prune_handoffs,
    handoffs,
    handoffs_deliver,
)
from agent_ops.garden_prune import PrunePolicy
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Herdr:
    return fake_host(monkeypatch)


@pytest.fixture
def decision(capsys: pytest.CaptureFixture[str]) -> DecisionCommand:
    return decision_command(capsys)


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return config_file(monkeypatch, tmp_path)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("basis", "self-authored"),
        ("basis", "division-local"),
        ("source", " "),
        ("expert", ""),
        ("action", ""),
        ("consequence", ""),
        ("recommendation", ""),
    ],
)
def test_qualification_refuses_invalid_provenance(name: str, value: str) -> None:
    row = JsonObject(id="q-demo", kind="question")
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    provenance = JsonObject.fromkeys(decision_records.PROVENANCE_FIELDS, "evidence")
    provenance = JsonObject(provenance, basis="binding-rule")
    provenance[name] = value
    assert not decision_records.qualify("q-demo", provenance)
    assert decision_records.list_decisions() == [row]


def test_oversee_question_is_excluded_from_scan_and_review(
    config: Path, host: Herdr, decision: DecisionCommand
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n')
    host.panes["wO:p1"] = (
        "oversee-live",
        "blocked",
        "oversee",
        "How should we proceed?\n\u276f 1. Wait\nEnter to select",
    )

    rows = json.loads(decision("scan"))
    assert {row["pane"] for row in rows if row["kind"] == "question"} == {
        "wA:p1",
        "wA:p3",
    }
    _ = decision("tick")
    assert all(row["pane"] != "wO:p1" for row in decision_records.list_decisions())
    assert {
        item.division
        for item in handoffs.list_handoffs()
        if item.title.startswith("Review Herdr question")
    } == {"demo"}


def test_decision_scan_notice_coalesces_until_read(
    host: Herdr, decision: DecisionCommand
) -> None:
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}

    def scan_notices() -> list[handoffs.Handoff]:
        return [
            item
            for item in handoffs.list_handoffs("oversee", inbox=True)
            if item.message.startswith("Run `agent-ops decisions scan`")
        ]

    first = briefs.add_brief(briefs.BriefInput("demo", "First review", "Evidence"))
    _ = decision("tick", now=100)
    [notice] = scan_notices()
    duplicate = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", notice.title, notice.message, inbox=True),
        now=notice.created - 1,
        receipt="h-message-old-duplicate",
    )
    second = briefs.add_brief(briefs.BriefInput("demo", "Second review", "Evidence"))
    _ = decision("tick", now=101)
    assert scan_notices() == [notice]
    retired = handoffs.find_handoff(duplicate.id)
    assert retired is not None
    assert retired.done == 101
    assert {row["id"] for row in json.loads(decision("scan"))} == {first.id, second.id}

    assert handoffs.acknowledge(notice, now=103) is not None
    _ = decision("tick", now=104)
    assert scan_notices() == []

    # Upgrading from legacy per-brief markers must preserve acknowledged notices.
    decision_records.path_for_decisions().with_name(
        "decision-scan-notice.json"
    ).unlink()
    _ = decision("tick", now=105)
    assert scan_notices() == []

    # Rebuilding the decision rows after inbox retention must preserve notification history.
    assert handoffs.mark_done(notice.id, now=105) is not None
    _ = garden_prune_handoffs.prune_handoffs(
        divisions.state_path(), 106, PrunePolicy(), None
    )
    assert handoffs.find_handoff(notice.id) is None
    divisions.write_json_list(decision_records.path_for_decisions(), [])
    _ = decision("tick", now=106)
    assert scan_notices() == []

    assert briefs.resolve_brief(second.id, now=107) is not None
    _ = decision("tick", now=108)
    assert scan_notices() == []

    revised = briefs.add_brief(
        briefs.BriefInput("demo", first.title, "Revised evidence"),
        merge_open=lambda old, new: (
            replace(old, summary=new.summary) if old.id == first.id else None
        ),
    )
    assert revised.id == first.id
    _ = decision("tick", now=109)
    [revision_notice] = scan_notices()
    assert revision_notice.id != notice.id
    assert handoffs.acknowledge(revision_notice, now=110) is not None
    _ = decision("tick", now=111)
    assert scan_notices() == []

    _ = briefs.add_brief(briefs.BriefInput("demo", "New review", "Evidence"))
    _ = decision("tick", now=112)
    [new_notice] = scan_notices()
    assert new_notice.id != notice.id


@pytest.mark.parametrize("stale_target", ["household", "oversee"])
def test_tick_reopens_and_routes_two_questions(
    monkeypatch: pytest.MonkeyPatch,
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    stale_target: str,
) -> None:
    config.write_text(
        '[divisions.demo]\nshort = "demo"\nparent = "household"\n[divisions.household]\nshort = "hh"\n'
    )
    host.panes["wH:p1"] = ("ovr-hh", "idle", "hh:ovr", "")

    def current() -> dict[str, object]:
        return json.loads(decision("next"))

    def revision() -> str:
        return next(
            row["id"] for row in json.loads(decision("scan")) if row["pane"] == "wA:p1"
        )

    def routes(title: str, *, include_done: bool = False) -> list[handoffs.Handoff]:
        items = handoffs.list_handoffs(include_done=include_done)
        return [h for h in items if title in h.title]

    del host.panes["wO:p1"]
    _ = decision("tick", now=100)
    assert {h.division for h in routes("Help demo recover")} == {"household"}
    host.panes["wO:p1"] = ("oversee-live", "idle", "oversee", "")
    _ = decision("tick", now=100)
    observed = {r["pane"]: r for r in json.loads(decision("list", "--all", "--json"))}
    first_id = observed["wA:p1"]["id"]
    second_id = observed["wA:p3"]["id"]
    assert json.loads(decision("next")) is None
    assert {h.division for h in routes("Review Herdr question")} == {"demo"}
    assert {h.division for h in routes("Help demo recover")} == {"household", "oversee"}
    _sent, failed = handoffs_deliver.deliver_pending(division="oversee", now=100)
    assert failed == []
    assert host.prompts == []

    legacy = decision_records.list_decisions()
    legacy[0].pop("semantic_key", None)
    legacy[0].pop("revision_id", None)
    legacy[0]["active"] = True
    divisions.write_json_list(decision_records.path_for_decisions(), legacy)
    assert json.loads(decision("next")) is None
    _ = decision("tick", now=100)
    assert decision_records.list_decisions()[0]["active"] is False

    def qualify(key: str, basis: str, source: str, *, status: int = 0) -> None:
        _ = decision(
            "qualify",
            key,
            f"--basis={basis}",
            f"--source={source}",
            "--expert=Demo release lead",
            "--action=Publish the named revision",
            "--consequence=Publishes externally",
            "--recommendation=Wait",
            *(() if basis == "owner-choice" else OWNER_GATE_ARGS),
            status=status,
        )

    _ = decision("answer", first_id, "Covered", "--evidence", "prior ruling", status=1)
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    qualify(first_id, "binding-rule", "Project charter section 4", status=1)
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    qualify(first_id, "binding-rule", "Project charter section 4")
    qualify(second_id, "owner-record", "h-20261210-1544-64fe")
    _ = decision("tick", now=101)
    first = current()
    assert first["provenance"]["source"] == "Project charter section 4"

    host.revisions["wA:p1"] = 11
    revision_id = revision()
    assert revision_id != first_id
    _ = decision("verify", first_id, status=1)
    _ = decision("answer", first_id, "Published", status=1)
    _ = decision("tick", now=102)
    _ = decision("verify", first_id)
    _ = decision("verify", revision_id)
    assert current() == first | {"revision_id": revision_id}
    assert len(json.loads(decision("list", "--all", "--json"))) == 3
    assert len(routes("Review Herdr question")) == 2
    assert len(routes("Help demo recover")) == 6
    assert not host.prompts

    del host.panes["wO:p1"]
    host.panes["wO:p2"] = ("oversee-replacement", "idle", "oversee", "")
    _ = decision("tick", now=102)
    assert current()["id"] == first["id"]
    assert not host.prompts

    original = host.panes["wA:p1"]
    host.panes["wA:p1"] = (*original[:3], "A different scope?\nEnter to select")
    qualify(first_id, "binding-rule", "Project charter section 4", status=1)
    _ = decision("answer", first_id, "Published", status=1)
    host.panes["wA:p1"] = original
    nona = "se-book-work:docs/architecture/cruise-of-the-nona.md"
    _ = decision("answer", revision_id, "Published", "--knowledge", nona)
    _ = decision("tick", now=103)
    second = current()
    assert second["id"] == second_id
    proposal = "machine-configuration-common:agents/projects/oxipng-pybind.md (proposal 1151804)"
    py_pi = "Direct pushes are allowed after checking for publication. Each production PyPI release needs fresh owner approval."
    evidence = "h-20261210-1544-64fe"
    _ = decision(
        "answer",
        str(second["id"]),
        py_pi,
        f"--evidence={evidence}",
        f"--knowledge={proposal}",
    )
    _ = decision("tick", now=104)
    assert json.loads(decision("next")) is None
    answer_routes = routes("Owner answer")

    first_route = next(h for h in answer_routes if first_id in h.title)
    assert first_route.division == "demo"
    assert f"decisions verify {first_id}" in first_route.message
    assert nona in first_route.message
    assert any(proposal in h.message and py_pi in h.message for h in answer_routes)
    assert cli.main(["handoff", "done", first_route.id], now=105) == 1
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    assert cli.main(["handoff", "done", first_route.id], now=105) == 0
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    _ = decision("tick", now=105)
    records = {row["id"]: row for row in decision_records.list_decisions()}
    record = records[first_id]
    assert record["route_receipt"] == first_route.id
    assert record["acknowledged"] == 105
    assert record.get("cleared") is None
    host.panes["wA:p1"] = ("ovr-demo-7104", "idle", "demo:ovr", "")
    _ = decision("tick", now=106)
    _ = decision("tick", now=107)
    assert len(routes("Owner answer", include_done=True)) == 2
    results = {r["id"]: r for r in json.loads(decision("list", "--all", "--json"))}
    assert results[first["id"]]["division_knowledge"] == nona
    assert results[first["id"]]["cleared"] == 106
    assert results[second["id"]]["answer"] == py_pi
    assert results[second["id"]]["ruling_evidence"] == evidence

    host.panes["wA:p1"] = original
    if stale_target == "household":
        del host.panes["wO:p2"]
    _ = decision("tick", now=108)
    _ = decision("tick", now=108)
    stale = routes("stale owner dialog")
    assert [(h.id, h.division, h.created) for h in stale] == [
        (f"h-{first_id}-stale-{stale_target}", stale_target, 108)
    ]

    host.panes["wA:p1"] = ("ovr-demo", "idle", "demo:ovr", "")
    _ = decision("tick", now=109)
    host.revisions["wA:p1"] = 12
    host.panes["wA:p1"] = original
    _ = decision("tick", now=110)
    assert json.loads(decision("next")) is None
    revised = revision()
    qualify(revised, "owner-choice", "Division charter section 5")
    _ = decision("tick", now=110)
    assert current()["id"] == revised
    assert routes("stale owner dialog") == stale

    host.panes["wA:p1"] = ("ovr-demo-7104", "idle", "demo:ovr", "")
    delivered, failed = handoffs_deliver.deliver_pending(division="demo", now=111)
    assert delivered
    assert failed == []
    assert host.prompts == []


def test_finance_adr_0006_stays_local_and_release_still_reaches_owner(
    tmp_path: Path, config: Path, host: Herdr, decision: DecisionCommand
) -> None:
    repo = str(tmp_path / "statement-parsing")
    scope = "redesign:src"
    owner = briefs.add_brief(
        briefs.BriefInput(
            "finance", "ADR 0006 owner grant b-20261210-2012-080b", scope, "info"
        )
    )
    config.write_text(
        f'[divisions.finance]\nshort = "fin"\nrepos = ["{repo}"]\n'
        f'[[sprawl_delegations]]\nrepo = "{repo}"\ndivision = "finance"\n'
        f'kinds = ["redesign"]\ntarget = "src"\nevidence = "{owner.id}"\n'
    )
    host.panes = {
        "wK5:p5": (
            "ovr-fin",
            "blocked",
            "fin:ovr",
            "Statement-parsing ADR 0006: accept document and plugins charters?\n"
            "\u276f 1. Approve split, 2100/2700/52 budgets, and generate dependency rules\n"
            "2. Delegate this ADR to Finance\nEnter to select",
        ),
        "wK5:p6": (
            "release",
            "blocked",
            "fin:ao",
            "Publish statement-parsing to production?\n\u276f 1. Publish\nEnter to select",
        ),
    }

    _ = decision("tick")
    adr, release = (str(row["id"]) for row in decision_records.list_decisions())
    rows = decision_records.list_decisions()
    rows[0]["provenance"] = {
        "basis": "binding-rule",
        "source": "ADR 0006 at 198b652, lines 26 and 41, and Sprawl charter guidance",
        "expert": "b-20261210-1927-1764",
        "action": "Split src into document and plugins with budgets 2100/2700/52",
        "consequence": "Generate dependency rules and rewrite deep imports",
        "recommendation": "Approve the split",
        **OWNER_GATE_FIELDS,
    }
    divisions.write_json_list(decision_records.path_for_decisions(), rows)
    _ = decision("tick")
    assert decision_queue.active(decision_records.list_decisions()) == (
        rows[0] | {"active": True}
    )

    exact_terms = (
        "Reviewed 198b652 and budgets 2100/2700/52 in b-20261210-1927-1764.\n"
        "Owner correction b-20261210-2012-8011 and ADR grant b-20261210-2012-080b."
    )
    expert = briefs.add_brief(
        briefs.BriefInput(
            "finance",
            "Verified ADR terms",
            f"{exact_terms}\n{scope}",
            "info",
            repo=repo,
        )
    )
    lead = briefs.add_brief(
        briefs.BriefInput(
            "finance",
            "Finance accepted ADR 0006",
            f"{scope}\n{adr}",
            "decision",
            repo=repo,
        )
    )
    local = briefs.add_brief(
        briefs.BriefInput(
            "finance",
            "Finance disposition",
            f"{exact_terms}\n{scope}\n{adr}",
            "info",
            repo=repo,
        )
    )
    _ = decision("local", adr, local.id, "--scope", scope, status=1)
    (divisions.state_path() / "sprawl-approvals.json").write_text(
        json.dumps(
            [
                {
                    "repo": repo,
                    "overseer": "finance",
                    "kind": "redesign",
                    "target": "src",
                    "verdict": "approve",
                    "decision": lead.id,
                    "delegation": owner.id,
                    "expert_opinion": expert.id,
                }
            ]
        )
    )
    _ = decision(
        "local", adr, "docs/adr/0006-proposed-modules.md", "--scope", scope, status=1
    )
    _ = decision("local", release, local.id, "--scope", scope, status=1)
    _ = decision("local", adr, local.id, "--scope", scope)
    assert json.loads(decision("next")) is None
    wrong = briefs.add_brief(
        briefs.BriefInput(
            "finance", "Reused Sprawl grant", f"{scope}\n{release}", "info", repo=repo
        )
    )
    _ = decision("local", release, wrong.id, "--scope", scope, status=1)
    _ = decision(
        "qualify",
        release,
        "--basis=owner-record",
        "--source=Owner release policy requires fresh approval",
        "--expert=Finance release lead",
        "--action=Publish to production",
        "--consequence=Ships to customers",
        "--recommendation=Hold release",
        *OWNER_GATE_ARGS,
    )
    _ = decision("local", release, wrong.id, "--scope", scope, status=1)
    _ = decision("tick")
    active = decision_queue.active(decision_records.list_decisions())
    assert active is not None
    assert active["id"] == release
    assert decision_records.list_decisions()[0].get("answer") is None
    _ = decision("answer", release, "Hold release")
    _ = decision("tick")
    routes = [h for h in handoffs.list_handoffs() if h.title.startswith("Owner answer")]
    assert len(routes) == 1
    assert release in routes[0].title


@pytest.mark.parametrize(
    ("source", "owner", "reference", "run_ids"),
    [
        (
            "sys",
            "sys",
            "b-20261211-1331-3de6",
            "r-20261210-0201-a2aa r-20261209-2259-3a92 "
            "r-20261209-2255-4e9d r-20261209-2250-5b20",
        ),
        (
            "agent-practice",
            "agent-practice",
            "b-20261211-0947-33a7",
            "r-20261209-2107-154f",
        ),
        ("media", "media", "b-20261211-1202-da35", "r-20261210-0507-22a4"),
        (
            "agent-practice",
            "lgs",
            "b-20261211-0411-40a5",
            "r-20261210-0459-627d r-20261210-0300-42c4 r-20261210-0102-7659",
        ),
    ],
)
def test_expired_monitor_decision_stays_with_owning_lead(
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    source: str,
    owner: str,
    reference: str,
    run_ids: str,
) -> None:
    repo = config.parent / "local-generation-services"
    config.write_text(f'[divisions.lgs]\nrepos = ["{repo}"]\n')
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    pending = briefs.add_brief(
        briefs.BriefInput(
            source,
            "Authorize ending overdue monitors",
            f"{reference} {run_ids}",
            repo=repo.name if owner == "lgs" else "",
        )
    )
    held = briefs.add_brief(
        briefs.BriefInput(source, "Explicit owner hold", "Leave open")
    )
    grounds = (
        "--basis=reserved-action",
        "--expert=Lead",
        "--source=Original owner reservation",
        "--action=End run",
        "--consequence=End recorded in ledger",
        "--recommendation=Leave open",
        *OWNER_GATE_ARGS,
    )
    if owner == "sys":
        _ = decision("qualify", pending.id, *grounds)
    _ = decision("tick")
    active = json.loads(decision("next"))
    assert active["id"] == pending.id if owner == "sys" else active is None

    def add_info(
        div: str, title: str, body: str, path: str = str(repo)
    ) -> briefs.Brief:
        return briefs.add_brief(briefs.BriefInput(div, title, body, "info", path))

    checks = "expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false"
    summary = f"{pending.id}\n{checks}\n{run_ids}\n{reference}"
    evidence = add_info(owner, "Lead's verified monitor disposition", summary)
    wrong = add_info("other", "Other division's evidence", summary)
    _ = decision("local", pending.id, wrong.id, "--scope=expired-monitor", status=1)
    _ = decision("local", held.id, evidence.id, "--scope=expired-monitor", status=1)
    for bad in (
        checks.replace(" units=0", ""),
        checks.replace("hold=false", "hold=true"),
    ):
        refused = add_info(owner, "Bad", summary.replace(checks, bad))
        _ = decision(
            "local", pending.id, refused.id, "--scope=expired-monitor", status=1
        )
    _ = decision("local", pending.id, evidence.id, "--scope=expired-monitor")
    _ = decision("local", pending.id, evidence.id, "--scope=expired-monitor")
    _ = decision("qualify", pending.id, *grounds, status=1)
    _ = decision("qualify", held.id, "--basis=owner-record", *grounds[1:])
    hold_evidence = add_info(source, "Conflicting evidence", f"{held.id}\n{checks}", "")
    _ = decision(
        "local", held.id, hold_evidence.id, "--scope=expired-monitor", status=1
    )
    _ = decision("tick")
    assert json.loads(decision("next"))["id"] == held.id
    assert pending.id not in {brief.id for brief in briefs.list_briefs()}
    rows = json.loads(decision("list", "--all", "--json"))
    [row] = [r for r in rows if r["id"] == pending.id]
    assert row.get("answer") is None
    assert row["local_disposition"] == {
        "brief": evidence.id,
        "scope": "expired-monitor",
    }
    assert not [item for item in handoffs.list_handoffs() if not item.inbox]


CARVE_CHECKS = {
    "expired-monitor": (
        "expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false",
        (
            "missing",
            "",
            "workload=0->workload=1",
            "live-bindings=0->live-bindings=2",
            "hold=false->hold=true",
        ),
    ),
    "dead-tmp-clean": (
        "dead-tmp-clean path=/tmp/agent-ops open-handles=0 live-pid-ref=0 bound-sockets=0 min-ctime-min>=60",
        (
            "missing",
            "open-handles=0->open-handles=1",
            "live-pid-ref=0->live-pid-ref=1",
            "bound-sockets=0->bound-sockets=1",
            "min-ctime-min>=60->min-ctime-min>=30",
            "path=/tmp/agent-ops->path=/tmp/other",
        ),
    ),
}


@pytest.mark.parametrize("scope", sorted(CARVE_CHECKS))
@pytest.mark.parametrize("basis", ["", "--basis=owner-record"])
def test_carve_out_disposition_refuses_unsafe_evidence(
    config: Path, host: Herdr, decision: DecisionCommand, scope: str, basis: str
) -> None:
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    asked = briefs.add_brief(briefs.BriefInput("sys", "Carve-out item", "r-1"))
    _ = decision("tick")
    if basis:
        fields = ("expert=Lead", "source=Hold", "action=End", "consequence=Ledger")
        _ = decision(
            "qualify",
            asked.id,
            basis,
            *(f"--{f}" for f in (*fields, "recommendation=Keep")),
            *OWNER_GATE_ARGS,
        )
    valid, edits = CARVE_CHECKS[scope]

    def local(text: str, *, status: int = 0) -> None:
        brief = briefs.BriefInput("sys", "Check", f"{asked.id}\n{text}", "info")
        key = "b-missing" if text == "missing" else briefs.add_brief(brief).id
        _ = decision("local", asked.id, key, f"--scope={scope}", status=status)

    for edit in edits if not basis else ():
        local(valid.replace(*edit.split("->")) if "->" in edit else edit, status=1)
        assert "local_disposition" not in decision_records.list_decisions()[0]
    local(valid, status=1 if basis else 0)
    _ = decision("tick")
    assert (asked.id in {brief.id for brief in briefs.list_briefs()}) == bool(basis)


def test_brief_decision_reuses_queue_across_desk_rotation(
    monkeypatch: pytest.MonkeyPatch, host: Herdr, decision: DecisionCommand
) -> None:
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}

    chosen = briefs.add_brief(
        briefs.BriefInput(
            "demo", "Choose a publication target", "Wait or publish", repo="demo-repo"
        ),
        now=10,
    )
    assert [row["id"] for row in json.loads(decision("scan"))] == [chosen.id]
    _ = decision("tick")
    assert json.loads(decision("next")) is None
    host.completion_seq += 1
    _ = decision("tick")
    assert not host.prompts
    (review,) = decision_records.list_decisions()
    assert review["notified"] == f"decision:{chosen.id}:review"

    _ = decision(
        "qualify",
        chosen.id,
        "--basis=owner-choice",
        "--source=Division evidence",
        "--expert=Demo lead",
        "--action=Publish",
        "--consequence=External sharing",
        "--recommendation=Wait",
    )
    _ = decision("tick")
    assert json.loads(decision("next"))["id"] == chosen.id
    host.panes["desk:p2"] = host.panes.pop("desk:p1")
    _ = decision("tick")
    assert json.loads(decision("next"))["id"] == chosen.id
    _ = decision("verify", chosen.id)
    _ = decision("answer", chosen.id, "Hold publication", "--knowledge=demo/decisions")
    _ = decision("tick", now=101)
    _ = decision("tick", now=102)
    assert json.loads(decision("next")) is None
    [receipt] = [item for item in handoffs.list_handoffs() if not item.inbox]
    assert (receipt.repo, receipt.division) == ("demo-repo", "demo")
    for term in (chosen.title, "Hold publication", "demo/decisions"):
        assert term in receipt.message
    assert chosen.id in {brief.id for brief in briefs.list_briefs()}
    assert cli.main(["handoff", "done", receipt.id], now=103) == 1
    with monkeypatch.context() as lead:
        lead.setenv("AGENT_RUNS_DIVISION", "demo")
        assert cli.main(["handoff", "done", receipt.id], now=103) == 0
    state, policy = divisions.state_path(), PrunePolicy()
    for now in (104, 105):
        _ = garden_prune_handoffs.prune_handoffs(state, now, policy, None)
        _ = decision("tick", now=now)
    assert handoffs.find_handoff(receipt.id) is None
    assert chosen.id not in {brief.id for brief in briefs.list_briefs()}
    rows = json.loads(decision("list", "--all", "--json"))
    row = next(r for r in rows if r["id"] == chosen.id)
    assert (row["acknowledged"], row["cleared"]) == (103, 104)


def test_archived_review_receipts_are_never_requeued(
    config: Path, host: Herdr, decision: DecisionCommand
) -> None:
    del host
    _ = config.write_text('[divisions.demo]\nshort = "demo"\n')
    for now in (100, 9e5):
        _ = garden_prune_handoffs.prune_handoffs(
            divisions.state_path(), now, PrunePolicy(), None
        )
        _ = decision("tick", now=now)
    assert not [h.id for h in handoffs.list_handoffs() if h.id.endswith("-review")]
