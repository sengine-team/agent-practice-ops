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
from agent_ops.brief_records import Brief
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
    assert {r["pane"] for r in rows if r["kind"] == "question"} == {"wA:p1", "wA:p3"}
    _ = decision("tick")
    assert all(row["pane"] != "wO:p1" for row in decision_records.list_decisions())
    reviewed = [
        h for h in handoffs.list_handoffs() if h.title.startswith("Review Herdr")
    ]
    assert {item.division for item in reviewed} == {"demo"}


def _qflags(
    basis: str, source: str = "Evidence", *, gate: bool = True
) -> tuple[str, ...]:
    base = (
        f"--basis={basis}",
        f"--source={source}",
        "--expert=Lead",
        "--action=Act",
        "--consequence=Impact",
        "--recommendation=Wait",
    )
    return (*base, *(OWNER_GATE_ARGS if gate else ()))


def _sprawl_grant(repo: str, div: str, ids: tuple[str, str, str]) -> None:
    row = JsonObject(
        repo=repo, overseer=div, kind="redesign", target="src", verdict="approve"
    )
    row.update(decision=ids[0], delegation=ids[1], expert_opinion=ids[2])
    divisions.write_json_list(divisions.state_path() / "sprawl-approvals.json", [row])


def _sprawl_cfg(cfg: Path, div: str, short: str, repo: str, deleg: str) -> None:
    head = f'[divisions.{div}]\nshort = "{short}"\nrepos = ["{repo}"]\n'
    rule = f'[[sprawl_delegations]]\nrepo = "{repo}"\ndivision = "{div}"\n'
    _ = cfg.write_text(
        f'{head}{rule}kinds = ["redesign"]\ntarget = "src"\nevidence = "{deleg}"\n'
    )


def test_decision_scan_notice_coalesces_until_read(
    tmp_path: Path, config: Path, host: Herdr, decision: DecisionCommand
) -> None:
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    bi, hi = briefs.BriefInput, handoffs.HandoffInput

    def add(
        t: str,
        body: str = "Evidence",
        sev: briefs.Severity = "decision",
        repo: str = "",
    ) -> briefs.Brief:
        # The demo lead has no desk grace here: these briefs go straight to oversee.
        tail = "\nescalate: oversee" if sev == "decision" else ""
        return briefs.add_brief(bi("demo", t, body + tail, sev, repo))

    def scan_notices() -> list[handoffs.Handoff]:
        inbox = handoffs.list_handoffs("oversee", inbox=True)
        return [
            i for i in inbox if i.message.startswith("Run `agent-ops decisions scan`")
        ]

    def put_notice(title: str, msg: str, when: float, rcpt: str) -> handoffs.Handoff:
        return handoffs.add_handoff(
            hi("oversee", title, msg, inbox=True), now=when, receipt=rcpt
        )

    def assert_done(hid: str, when: float) -> None:
        found = handoffs.find_handoff(hid)
        assert found is not None
        assert found.done == when

    first = add("First review")
    _ = decision("tick", now=100)
    [notice] = scan_notices()
    dup = put_notice(
        notice.title, notice.message, notice.created - 1, "h-message-old-duplicate"
    )
    second = add("Second review")
    _ = decision("tick", now=101)
    assert scan_notices() == [notice]
    assert_done(dup.id, 101)
    assert {r["id"] for r in json.loads(decision("scan"))} == {first.id, second.id}

    assert handoffs.acknowledge(notice, now=103) is not None
    _ = decision("tick", now=104)
    [followup] = scan_notices()
    assert second.id in followup.message
    assert first.id not in followup.message
    assert handoffs.acknowledge(followup, now=104) is not None

    # Upgrading from legacy per-brief markers must preserve acknowledged notices.
    dec_path = decision_records.path_for_decisions()
    wm_path = dec_path.with_name("decision-scan-notice.json")
    wm_path.unlink()
    _ = decision("tick", now=105)
    assert scan_notices() == []

    # Rebuilding the decision rows after inbox retention must preserve notification history.
    assert handoffs.mark_done(notice.id, now=105) is not None
    _ = garden_prune_handoffs.prune_handoffs(
        divisions.state_path(), 106, PrunePolicy(), None
    )
    assert handoffs.find_handoff(notice.id) is None
    divisions.write_json_list(dec_path, [])
    _ = decision("tick", now=106)
    assert scan_notices() == []

    assert briefs.resolve_brief(second.id, now=107) is not None
    _ = decision("tick", now=108)
    assert scan_notices() == []

    def merge_first(old: briefs.Brief, new: briefs.Brief) -> briefs.Brief | None:
        return replace(old, summary=new.summary) if old.id == first.id else None

    revised = briefs.add_brief(
        bi("demo", first.title, "Revised evidence\nescalate: oversee"),
        merge_open=merge_first,
    )
    assert revised.id == first.id
    _ = decision("tick", now=109)
    [rev_notice] = scan_notices()
    assert rev_notice.id != notice.id
    assert handoffs.acknowledge(rev_notice, now=110) is not None
    _ = decision("tick", now=111)
    assert scan_notices() == []

    # Verified division-local Sprawl grants suppress review notices; invalid ones still notify.
    repo = str(tmp_path / "demo-repo")
    deleg = add("Owner grant", "redesign:src", "info")
    exp = add("Expert", "redesign:src", "info", repo)
    _sprawl_cfg(config, "demo", "demo", repo, deleg.id)
    ok_sprawl = add("Exact Sprawl scope", "redesign:src", repo=repo)
    _sprawl_grant(repo, "demo", (ok_sprawl.id, deleg.id, exp.id))
    _ = decision("tick", now=112)
    assert scan_notices() == []
    bad_sprawl = add("Unverified Sprawl", "redesign:src", repo=repo)
    _sprawl_grant(repo, "demo", (bad_sprawl.id, "b-missing", "b-missing"))
    _ = decision("tick", now=113)
    [bad_notice] = scan_notices()
    assert bad_sprawl.id in bad_notice.message
    assert handoffs.acknowledge(bad_notice, now=114) is not None
    assert briefs.resolve_brief(bad_sprawl.id, now=114) is not None
    _ = decision("tick", now=114)

    # Clearing a transient brief before read retires its notice; surviving coalesced briefs re-notify.
    transient = add("Transient review", "Check")
    _ = decision("tick", now=115)
    [tr_notice] = scan_notices()
    assert transient.id in tr_notice.message
    assert briefs.resolve_brief(transient.id, now=116) is not None
    _ = decision("tick", now=116)
    assert scan_notices() == []
    assert_done(tr_notice.id, 116)

    ephemeral = add("Ephemeral review", "Tmp")
    _ = decision("tick", now=117)
    [eph_notice] = scan_notices()
    fresh = add("New review")
    _ = decision("tick", now=118)
    assert scan_notices() == [eph_notice]
    assert briefs.resolve_brief(ephemeral.id, now=119) is not None
    host.panes = {"desk:p1": ("", "idle", "oversee", "")}
    _ = decision("tick", now=119)
    assert scan_notices() == []
    assert_done(eph_notice.id, 119)
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    _ = decision("tick", now=120)
    [new_notice] = scan_notices()
    assert new_notice.id not in (notice.id, eph_notice.id)
    assert fresh.id in new_notice.message
    assert handoffs.acknowledge(new_notice, now=121) is not None

    # A legacy unread notice lacking watermark pending survives a coalesced transient brief's resolution.
    msg = new_notice.message.splitlines()[0]
    legacy = put_notice(new_notice.title, msg, 121, "h-message-legacy-unread")
    wm = divisions.read_json_list(wm_path)
    wm[0].pop("pending", None)
    divisions.write_json_list(wm_path, wm)
    temp = add("Temp on legacy", "Tmp")
    _ = decision("tick", now=122)
    assert scan_notices() == [legacy]
    assert briefs.resolve_brief(temp.id, now=123) is not None
    _ = decision("tick", now=123)
    assert scan_notices() == [legacy]


def test_acknowledged_review_replay_with_stale_duplicate(
    host: Herdr,
) -> None:
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    for n in range(8):
        _ = briefs.add_brief(
            briefs.BriefInput("demo", f"Review {n}", "Evidence"), now=100 + n
        )
    assert decision_queue.tick(110)
    [notice] = handoffs.list_handoffs("oversee", inbox=True)
    assert "+3 more" in notice.message
    duplicate = handoffs.add_handoff(
        handoffs.HandoffInput("oversee", notice.title, notice.message, inbox=True),
        now=111,
        receipt="h-message-legacy-duplicate",
    )
    assert handoffs.acknowledge(notice, now=112) is not None
    before = briefs.list_briefs()
    for now in range(113, 123):
        assert decision_queue.tick(now)
        assert handoffs.list_handoffs("oversee", inbox=True) == []
    assert briefs.list_briefs() == before
    assert {
        item.id for item in handoffs.list_handoffs("oversee", include_done=True)
    } == {
        notice.id,
        duplicate.id,
    }

    new = briefs.add_brief(
        briefs.BriefInput("demo", "New review", "New evidence"), now=123
    )
    assert decision_queue.tick(124)
    [fresh] = handoffs.list_handoffs("oversee", inbox=True)
    assert new.id in fresh.message


@pytest.mark.parametrize("stale_target", ["homelab", "oversee"])
def test_tick_reopens_and_routes_two_questions(
    monkeypatch: pytest.MonkeyPatch,
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    stale_target: str,
) -> None:
    config.write_text(
        '[divisions.demo]\nshort = "demo"\nparent = "homelab"\n[divisions.homelab]\nshort = "hh"\n'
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
    assert {h.division for h in routes("Help demo recover")} == {"homelab"}
    host.panes["wO:p1"] = ("oversee-live", "idle", "oversee", "")
    _ = decision("tick", now=100)
    observed = {r["pane"]: r for r in json.loads(decision("list", "--all", "--json"))}
    first_id = observed["wA:p1"]["id"]
    second_id = observed["wA:p3"]["id"]
    assert json.loads(decision("next")) is None
    assert {h.division for h in routes("Review Herdr question")} == {"demo"}
    assert {h.division for h in routes("Help demo recover")} == {"homelab", "oversee"}
    _sent, failed = handoffs_deliver.deliver_pending(
        decision_queue.inspection_notice_state, division="oversee", now=100
    )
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
        args = _qflags(basis, source, gate=basis != "owner-choice")
        _ = decision("qualify", key, *args, status=status)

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
    assert len(routes("Help demo recover")) == 4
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
    title_doc = "sample-books:docs/architecture/example-title.md"
    _ = decision("answer", revision_id, "Published", "--knowledge", title_doc)
    _ = decision("tick", now=103)
    second = current()
    assert second["id"] == second_id
    proposal = "shared-config:agents/projects/example-binding.md (proposal 1151804)"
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
    assert title_doc in first_route.message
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
    assert (
        results[first["id"]]["division_knowledge"],
        results[first["id"]]["cleared"],
    ) == (title_doc, 106)
    assert (
        results[second["id"]]["answer"],
        results[second["id"]]["ruling_evidence"],
    ) == (py_pi, evidence)

    host.panes["wA:p1"] = original
    if stale_target == "homelab":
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
    delivered, failed = handoffs_deliver.deliver_pending(
        decision_queue.inspection_notice_state, division="demo", now=111
    )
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
    _sprawl_cfg(config, "finance", "fin", repo, owner.id)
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

    def fin(title: str, body: str, sev: briefs.Severity = "info") -> briefs.Brief:
        return briefs.add_brief(briefs.BriefInput("finance", title, body, sev, repo))

    expert = fin("Verified ADR terms", f"{exact_terms}\n{scope}")
    lead = fin("Finance accepted ADR 0006", f"{scope}\n{adr}", "decision")
    local = fin("Finance disposition", f"{exact_terms}\n{scope}\n{adr}")
    _ = decision("local", adr, local.id, "--scope", scope, status=1)
    _sprawl_grant(repo, "finance", (lead.id, owner.id, expert.id))
    _ = decision(
        "local", adr, "docs/adr/0006-proposed-modules.md", "--scope", scope, status=1
    )
    _ = decision("local", release, local.id, "--scope", scope, status=1)
    _ = decision("local", adr, local.id, "--scope", scope)
    assert json.loads(decision("next")) is None
    wrong = fin("Reused Sprawl grant", f"{scope}\n{release}")
    _ = decision("qualify", release, *_qflags("owner-record", "Owner release policy"))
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


_EXPIRED_CASES = [
    (
        "sys",
        "sys",
        "b-20261211-1331-3de6",
        "r-20261210-0201-a2aa r-20261209-2259-3a92 r-20261209-2255-4e9d r-20261209-2250-5b20",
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
]


@pytest.mark.parametrize(("source", "owner", "reference", "run_ids"), _EXPIRED_CASES)
def test_expired_monitor_decision_stays_with_owning_lead(
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    source: str,
    owner: str,
    reference: str,
    run_ids: str,
) -> None:
    repo = config.parent / "image-services"
    config.write_text(f'[divisions.lgs]\nrepos = ["{repo}"]\n')
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    bi = briefs.BriefInput
    pending = briefs.add_brief(
        bi(
            source,
            "Authorize ending overdue monitors",
            f"{reference} {run_ids}",
            repo=repo.name if owner == "lgs" else "",
        )
    )
    held = briefs.add_brief(bi(source, "Explicit owner hold", "Leave open"))
    grounds = _qflags("reserved-action", "Original owner reservation")
    if owner == "sys":
        _ = decision("qualify", pending.id, *grounds)
    _ = decision("tick")
    active = json.loads(decision("next"))
    assert active["id"] == pending.id if owner == "sys" else active is None

    def add_info(
        div: str, title: str, body: str, path: str = str(repo)
    ) -> briefs.Brief:
        return briefs.add_brief(briefs.BriefInput(div, title, body, "info", path))

    def local(did: str, ref: str, *, status: int = 0) -> None:
        _ = decision("local", did, ref, "--scope=expired-monitor", status=status)

    checks = "expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false"
    summary = f"{pending.id}\n{checks}\n{run_ids}\n{reference}"
    evidence = add_info(owner, "Lead's verified monitor disposition", summary)
    wrong = add_info("other", "Other division's evidence", summary)
    local(pending.id, wrong.id, status=1)
    local(held.id, evidence.id, status=1)
    for bad in (
        checks.replace(" units=0", ""),
        checks.replace("hold=false", "hold=true"),
    ):
        local(
            pending.id,
            add_info(owner, "Bad", summary.replace(checks, bad)).id,
            status=1,
        )
    local(pending.id, evidence.id)
    local(pending.id, evidence.id)
    _ = decision("qualify", pending.id, *grounds, status=1)
    _ = decision("qualify", held.id, "--basis=owner-record", *grounds[1:])
    hold_ev = add_info(source, "Conflicting evidence", f"{held.id}\n{checks}", "")
    local(held.id, hold_ev.id, status=1)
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

    _ = decision("qualify", chosen.id, *_qflags("owner-choice", gate=False))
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
    state, policy = divisions.state_path(), PrunePolicy()
    for now in (100, 9e5):
        _ = garden_prune_handoffs.prune_handoffs(state, now, policy, None)
        _ = decision("tick", now=now)
    assert not [h.id for h in handoffs.list_handoffs() if h.id.endswith("-review")]


@pytest.mark.parametrize("label", ["demo:ovr", "demo:ao", "foreign"])
def test_question_recovery_respects_workspace_and_deduplicates_revisions(
    config: Path, host: Herdr, decision: DecisionCommand, label: str
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n')
    pane = "wA:p1"
    lead, _, _, screen = host.panes[pane]
    del host.panes["wA:p3"]
    for revision in (10, 11):
        host.revisions[pane] = revision
        host.panes[pane] = (lead, "blocked", label, screen)
        _ = decision("tick", now=100 + revision * 10)
        host.panes[pane] = (lead, "blocked", label, "")
        _ = decision("tick", now=101 + revision * 10)
        host.panes[pane] = (lead, "working", label, "")
        _ = decision("tick", now=102 + revision * 10)

    receipts = handoffs.list_handoffs("oversee", include_done=True)
    assert sum(item.id.endswith("-review-recovery-oversee") for item in receipts) == (
        1 if label == "foreign" else 0
    )


def test_table_parks_active_question_and_reopen_restores_it(
    monkeypatch: pytest.MonkeyPatch,
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n')
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    first = briefs.add_brief(
        briefs.BriefInput("demo", "First owner choice", "Pick A", repo="demo"),
        now=10,
    )
    second = briefs.add_brief(
        briefs.BriefInput("demo", "Second owner choice", "Pick B", repo="demo"),
        now=11,
    )
    _ = decision("tick")
    flags = _qflags("owner-choice", gate=False)
    _ = decision("qualify", first.id, *flags)
    _ = decision("qualify", second.id, *flags)
    _ = decision("tick")
    active = str(json.loads(decision("next"))["id"])
    other = second.id if active == first.id else first.id
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    _ = decision("table", active, "--desk", "demo", status=1)
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    _ = decision("table", active, "--desk", "missing", status=1)
    _ = decision("table", active, "--desk", "demo")
    parked = next(r for r in decision_records.list_decisions() if r["id"] == active)
    assert parked["tabled_desk"] == "demo"
    assert parked["provenance"]["basis"] == "owner-choice"
    assert json.loads(decision("next"))["id"] == other
    _ = decision("answer", active, "Hold", status=1)
    _ = decision("reopen", "--desk", "demo")
    restored = next(r for r in decision_records.list_decisions() if r["id"] == active)
    assert restored.get("tabled") is None
    assert restored["provenance"]["basis"] == "owner-choice"
    assert json.loads(decision("next"))["id"] == other
    _ = decision("answer", other, "Later")
    _ = decision("tick", now=101)
    assert json.loads(decision("next"))["id"] == active


def _inspection_notices(division: str, kind: str) -> list[handoffs.Handoff]:
    inbox = handoffs.list_handoffs(division, inbox=True)
    return [n for n in inbox if f"Inspect Herdr {kind}" in n.message]


def test_cleared_oversee_unknown_dialog_closes_stale_self_directed_notice(
    config: Path, host: Herdr, decision: DecisionCommand
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n')
    host.panes = {
        "wO:p1": ("oversee", "blocked", "oversee", "Transient waiting banner"),
        "wO:p2": ("oversee-auth", "blocked", "oversee", "Sign in to continue"),
        "wO:p3": ("oversee-failure", "blocked", "oversee", "Fatal error"),
    }

    _ = decision("tick", now=10)
    delivered, failed = handoffs_deliver.deliver_pending(
        decision_queue.inspection_notice_state, division="oversee", now=12
    )
    assert not failed
    assert any(h.title.startswith("Inspect Herdr unknown") for h in delivered)
    assert any(h.title.startswith("Inspect Herdr auth") for h in delivered)
    failure = next(h for h in delivered if h.title.startswith("Inspect Herdr failure"))

    host.panes["wO:p1"] = ("oversee", "idle", "oversee", "")
    host.panes["wO:p3"] = ("oversee-failure", "idle", "oversee", "")
    _ = decision("tick", now=40)

    open_handoffs = handoffs.list_handoffs("oversee")
    assert not [h for h in open_handoffs if h.title.startswith("Inspect Herdr unknown")]
    assert [h for h in open_handoffs if h.title.startswith("Inspect Herdr auth")]
    assert failure.id in {h.id for h in open_handoffs}
    assert _inspection_notices("oversee", "failure")
    assert not _inspection_notices("oversee", "unknown")


@pytest.mark.parametrize("parent_done", [False, True])
def test_cleared_unknown_dialog_closes_queued_handoff_and_inbox_notice(
    config: Path, host: Herdr, decision: DecisionCommand, parent_done: bool
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n[divisions.demo-video]\n')
    host.panes = {
        "desk:p1": ("oversee", "idle", "oversee", ""),
        "wA:p1": ("demo-worker", "blocked", "demo:ao", "Transient modal"),
    }
    brief = Brief(
        id="b-20261218-0057-60b4",
        division="demo-video",
        title="Lust pose: vices-right layout is settled; only the A/B/C pick is the owner's",
        summary="Pick A, B, or C for the Lust pose. The vices-right layout is settled.",
        severity="decision",
        created=10,
        repo="demo-video",
    )
    divisions.write_json_list(
        briefs.briefs_dir() / "demo-video.json", [brief.to_dict()]
    )
    _ = decision("tick", now=10)
    _ = decision("qualify", brief.id, *_qflags("owner-choice", gate=False))
    _ = decision("tick", now=11)
    assert json.loads(decision("next"))["id"] == brief.id

    delivered, failed = handoffs_deliver.deliver_pending(
        decision_queue.inspection_notice_state, division="demo", now=12
    )
    assert not failed
    parent = next(h for h in delivered if h.title.startswith("Inspect Herdr unknown"))
    if parent_done:
        assert handoffs.mark_done(parent.id, now=13) is not None
    assert _inspection_notices("demo", "unknown")

    host.panes["wA:p1"] = ("demo-worker", "working", "demo:ao", "Back to work")
    _ = decision("tick", now=40)

    assert not [
        h
        for h in handoffs.list_handoffs("demo")
        if h.title.startswith("Inspect Herdr unknown")
    ]
    assert not _inspection_notices("demo", "unknown")
    assert json.loads(decision("next"))["id"] == brief.id
    assert brief in briefs.list_briefs()
    closed = handoffs.find_handoff(parent.id)
    assert closed is not None
    assert closed.done == (13 if parent_done else 40)


def test_reappearing_unknown_gets_one_new_inspection_per_appearance(
    config: Path, host: Herdr, decision: DecisionCommand
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n')
    pane = "wA:p1"
    unknown = ("demo-worker", "blocked", "demo:ao", "Transient modal")
    host.panes = {pane: unknown}
    previous_receipts: set[str] = set()
    decision_id = ""

    for now in (10, 20, 30):
        host.panes[pane] = unknown
        _ = decision("tick", now=now)
        _ = decision("tick", now=now + 1)
        (row,) = decision_records.list_decisions()
        (item,) = handoffs.list_handoffs("demo")
        assert item.id not in previous_receipts
        assert row["route_receipt"] == item.id
        assert row.get("acknowledged") is None
        if not decision_id:
            decision_id = row["id"]
        assert row["id"] == decision_id
        previous_receipts.add(item.id)

        host.panes[pane] = ("demo-worker", "working", "demo:ao", "Back to work")
        _ = decision("tick", now=now + 2)
        assert not handoffs.list_handoffs("demo")


def test_stale_question_notice_is_closed_and_unavailable_one_kept() -> None:
    def add(receipt: str) -> handoffs.Handoff:
        item = handoffs.HandoffInput(
            "demo", receipt, "Body", decision_notice="inspection"
        )
        return handoffs.add_handoff(item, now=10, receipt=receipt)

    gone, unread = add("h-q-gone-route"), add("h-q-unread-route")

    def check(item: handoffs.Handoff, _now: float) -> str:
        return "stale" if item.id == gone.id else "unavailable"

    delivered, failed = handoffs_deliver.deliver_pending(check, now=12)
    assert (delivered, failed) == ([], [])
    closed, kept = handoffs.find_handoff(gone.id), handoffs.find_handoff(unread.id)
    assert closed is not None
    assert kept is not None
    assert (closed.done, kept.done) == (12, None)


def test_authority_deferral_bypasses_lead_grace_and_escalates(
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import commands

    config.write_text('[divisions.demo]\nshort = "demo"\n')
    host.panes.clear()
    notifications: list[list[str]] = []
    real_make_runner = commands.make_runner

    def fake_make_runner(
        program: str, *, seconds: float = commands.COMMAND_SECONDS
    ) -> commands.Runner:
        if program == "notify-send":

            def _notify(args: object) -> commands.CommandResult:
                notifications.append(list(args) if isinstance(args, list) else [])
                return commands.CommandResult(returncode=0)

            return _notify
        return real_make_runner(program, seconds=seconds)

    monkeypatch.setattr(commands, "make_runner", fake_make_runner)

    target = briefs.add_brief(
        briefs.BriefInput(
            division="demo",
            title="U2 plan: approve plates.json as new wire format",
            summary="Needs owner approval for wire format.",
            severity="decision",
            repo="demo-repo",
        ),
        now=100.0,
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            division="demo",
            title="U2/U3 deferred",
            summary=f"defer authority {target.id} handoff h-u2",
            severity="info",
            repo="demo-repo",
        ),
        now=105.0,
    )
    # Seed review_notified_at to verify lead grace is cleared on authority deferral.
    divisions.write_json_list(
        decision_records.path_for_decisions(),
        [
            JsonObject(
                id=target.id,
                source="brief",
                pane="",
                kind="question",
                division="demo",
                repo="demo-repo",
                title=target.title,
                summary=target.summary,
                seen=target.created,
                review_notified_at=100.0,
            )
        ],
    )

    _ = decision("tick", now=110.0)
    rows = decision_records.list_decisions()
    (row,) = [r for r in rows if r["id"] == target.id]
    receipt = f"h-authority-defer-{target.id}"
    assert row.get("review_notified_at") is None
    assert row.get("authority_escalated_receipt") == receipt
    escalated = handoffs.find_handoff(receipt)
    assert escalated is not None
    assert escalated.division == divisions.OVERSEE_DIVISION
    assert escalated.priority == "urgent"
    assert len(notifications) == 1

    # Repeated ticks are idempotent: no duplicate handoff or notification.
    _ = decision("tick", now=120.0)
    assert len(notifications) == 1


def test_authority_deferral_promotes_untracked_brief_and_skips_resolved(
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_ops import commands

    config.write_text('[divisions.demo]\nshort = "demo"\n')
    host.panes.clear()
    notifications: list[list[str]] = []
    real_make_runner = commands.make_runner

    def fake_make_runner(
        program: str, *, seconds: float = commands.COMMAND_SECONDS
    ) -> commands.Runner:
        if program == "notify-send":

            def _notify(args: object) -> commands.CommandResult:
                notifications.append(list(args) if isinstance(args, list) else [])
                return commands.CommandResult(returncode=0)

            return _notify
        return real_make_runner(program, seconds=seconds)

    monkeypatch.setattr(commands, "make_runner", fake_make_runner)

    open_info = briefs.add_brief(
        briefs.BriefInput(
            division="demo",
            title="Need release gate",
            summary="Waiting on authority.",
            severity="info",
            repo="demo-repo",
        ),
        now=100.0,
    )
    resolved_target = briefs.add_brief(
        briefs.BriefInput(
            division="demo",
            title="Already settled",
            summary="Done.",
            severity="decision",
            repo="demo-repo",
        ),
        now=100.0,
    )
    _ = briefs.resolve_brief(resolved_target.id, now=101.0)
    _ = briefs.add_brief(
        briefs.BriefInput(
            division="demo",
            title="Deferred items",
            summary=(
                f"defer authority {open_info.id}; defer authority {resolved_target.id}"
            ),
            severity="info",
            repo="demo-repo",
        ),
        now=105.0,
    )

    _ = decision("tick", now=110.0)
    ids = {r["id"] for r in decision_records.list_decisions()}
    assert open_info.id in ids
    assert resolved_target.id not in ids
    assert handoffs.find_handoff(f"h-authority-defer-{open_info.id}") is not None
    assert handoffs.find_handoff(f"h-authority-defer-{resolved_target.id}") is None
    assert len(notifications) == 1


def test_tick_clears_dialog_after_its_pane_disappears(host: Herdr) -> None:
    assert decision_queue.tick(100)
    pane = "wA:p1"
    assert any(
        r.get("pane") == pane and r.get("cleared") is None
        for r in decision_records.list_decisions()
    )
    del host.panes[pane]
    assert decision_queue.tick(101)
    [row] = [r for r in decision_records.list_decisions() if r.get("pane") == pane]
    assert row.get("cleared") == 101
    assert row.get("active") is False
