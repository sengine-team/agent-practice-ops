"""Repeated ticks, desk rotation, and owner answer routing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import cli, handoffs, handoffs_deliver
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


class Herdr:
    def __init__(self) -> None:
        self.panes = {
            "wA:p1": (
                "ovr-demo",
                "blocked",
                "demo:ovr",
                "\u276f 1. Reconcile Nona as published\nEnter to select",
            ),
            "wA:p2": ("worker", "blocked", "demo:ao", "Sign in to continue"),
            "wA:p3": (
                "another",
                "blocked",
                "demo:ao",
                "\u276f 1. Push\nEnter to select",
            ),
            "wO:p1": ("oversee-live", "blocked", "oversee", ""),
        }
        self.revisions: dict[str, int] = {}
        self.completion_seq = 1
        self.prompts: list[str] = []

    def run(self, args: Sequence[str]) -> CommandResult:
        match list(args):
            case ["agent", "list"]:
                rows = [
                    {
                        "pane_id": pane,
                        "name": name,
                        "agent_status": status,
                        "workspace_id": label,
                        "revision": self.revisions.get(pane, 10),
                        "completion_seq": self.completion_seq,
                    }
                    for pane, (name, status, label, _) in self.panes.items()
                ]
                return CommandResult(0, json.dumps({"result": {"agents": rows}}))
            case ["workspace", "list"]:
                labels = sorted({data[2] for data in self.panes.values()})
                rows = [{"workspace_id": label, "label": label} for label in labels]
                return CommandResult(0, json.dumps({"result": {"workspaces": rows}}))
            case ["pane", "read", pane, "--source", "visible", "--lines", _]:
                return CommandResult(0, self.panes[pane][3])
            case ["agent", "prompt", name, _]:
                self.prompts.append(name)
                return CommandResult(0)
            case _:
                raise AssertionError(args)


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
    from agent_ops import decision_records, divisions
    from agent_ops.jsontypes import JsonObject

    row = JsonObject(id="q-demo", kind="question")
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    provenance = JsonObject(
        dict.fromkeys(decision_records.PROVENANCE_FIELDS, "evidence")
    )
    provenance["basis"] = "binding-rule"
    provenance[name] = value
    assert not decision_records.qualify("q-demo", provenance)
    assert decision_records.list_decisions() == [row]


def test_tick_reopens_and_routes_two_questions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import decision_queue, decision_records, decisions_cli, divisions

    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    (config / "config.toml").write_text(
        '[divisions.demo]\nshort = "demo"\nparent = "household"\n[divisions.household]\nshort = "hh"\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    host = Herdr()
    host.panes["wH:p1"] = ("ovr-hh", "idle", "hh:ovr", "")
    monkeypatch.setattr(decision_queue, "make_runner", lambda *_a, **_kw: host.run)
    monkeypatch.setattr(decisions_cli, "make_runner", lambda *_a, **_kw: host.run)

    def decision(*args: str, now: float | None = None, status: int = 0) -> str:
        assert cli.main(["decisions", *args], now=now) == status
        return capsys.readouterr().out

    def current() -> dict[str, object]:
        return json.loads(decision("next"))

    def revision() -> str:
        return next(
            row["id"] for row in json.loads(decision("scan")) if row["pane"] == "wA:p1"
        )

    def routes(title: str, *, include_done: bool = False) -> list[handoffs.Handoff]:
        items = handoffs.list_handoffs(include_done=include_done)
        return [h for h in items if title in h.title]

    _ = decision("tick", now=100)
    assert {h.division for h in routes("Help demo recover")} == {"household"}
    host.panes["wO:p1"] = ("oversee-live", "idle", "oversee", "")
    _ = decision("tick", now=100)
    observed = {row["pane"]: row for row in json.loads(decision("list"))}
    first_id = observed["wA:p1"]["id"]
    second_id = observed["wA:p3"]["id"]
    assert json.loads(decision("next")) is None
    assert {h.division for h in routes("Review Herdr question")} == {"demo"}
    assert {h.division for h in routes("Help demo recover")} == {"household", "oversee"}
    sent, failed = handoffs_deliver.deliver_pending(
        division="oversee", now=100, herdr=host.run, ops_runner=host.run
    )
    assert sent
    assert not failed
    assert host.prompts == ["oversee-live"]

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
            status=status,
        )

    _ = decision("answer", first_id, "Covered", "--evidence", "prior ruling", status=1)
    qualify(first_id, "binding-rule", " ", status=1)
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
    _ = decision("verify", first_id, status=1)
    _ = decision("tick", now=102)
    _ = decision("verify", first_id)
    _ = decision("verify", revision_id)
    assert current() == first | {"revision_id": revision_id}
    assert len(json.loads(decision("list"))) == 3
    assert len(routes("Review Herdr question")) == 2
    assert len(routes("Help demo recover")) == 6
    assert host.prompts == ["oversee-live", "oversee-live"]

    del host.panes["wO:p1"]
    host.panes["wO:p2"] = ("oversee-replacement", "idle", "oversee", "")
    _ = decision("tick", now=102)
    assert current()["id"] == first["id"]
    assert host.prompts[-1] == "oversee-replacement"

    original = host.panes["wA:p1"]
    host.panes["wA:p1"] = (*original[:3], "A different scope?\nEnter to select")
    qualify(first_id, "binding-rule", "Project charter section 4", status=1)
    _ = decision("answer", first_id, "Published", status=1)
    host.panes["wA:p1"] = original
    nona = "se-book-work:docs/architecture/cruise-of-the-nona.md"
    _ = decision("answer", first_id, "Published", "--knowledge", nona)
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
    assert nona in first_route.message
    assert any(proposal in h.message and py_pi in h.message for h in answer_routes)
    assert cli.main(["handoff", "done", first_route.id], now=105) == 1
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    assert cli.main(["handoff", "done", first_route.id], now=105) == 0
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    _ = capsys.readouterr()
    host.panes["wA:p1"] = ("ovr-demo-7104", "idle", "demo:ovr", "")
    _ = decision("tick", now=106)
    _ = decision("tick", now=107)
    assert len(routes("Owner answer", include_done=True)) == 2
    results = {row["id"]: row for row in json.loads(decision("list"))}
    assert results[first["id"]]["acknowledged"] == 105
    assert results[first["id"]]["division_knowledge"] == nona
    assert results[first["id"]]["cleared"] == 106
    assert results[second["id"]]["answer"] == py_pi
    assert results[second["id"]]["ruling_evidence"] == evidence

    host.panes["wA:p1"] = original
    _ = decision("tick", now=108)
    stale = routes("stale owner dialog")
    assert len(stale) == 1
    assert str(first["id"]) in stale[0].title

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
        division="demo", now=111, herdr=host.run, ops_runner=host.run
    )
    assert delivered
    assert not failed
    assert host.prompts[-1] == "ovr-demo-7104"


def test_finance_adr_0006_stays_local_and_release_still_reaches_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import (
        briefs,
        decision_queue,
        decision_records,
        decisions_cli,
        divisions,
    )

    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    repo = str(tmp_path / "statement-parsing")
    scope = "redesign:src"
    owner = briefs.add_brief(
        briefs.BriefInput(
            "finance", "ADR 0006 owner grant b-20261210-2012-080b", scope, "info"
        )
    )
    (config / "config.toml").write_text(
        f'[divisions.finance]\nshort = "fin"\nrepos = ["{repo}"]\n'
        f'[[sprawl_delegations]]\nrepo = "{repo}"\ndivision = "finance"\n'
        f'kinds = ["redesign"]\ntarget = "src"\nevidence = "{owner.id}"\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    host = Herdr()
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
    monkeypatch.setattr(decision_queue, "make_runner", lambda *_a, **_kw: host.run)
    monkeypatch.setattr(decisions_cli, "make_runner", lambda *_a, **_kw: host.run)

    def decision(*args: str, status: int = 0) -> object:
        assert cli.main(["decisions", *args], now=100) == status
        output = capsys.readouterr().out
        return json.loads(output) if args[0] in ("list", "next") else output

    _ = decision("tick")
    adr, release = (str(row["id"]) for row in decision_records.list_decisions())
    # Replay qualification with the grounds given in the Finance escalation.
    rows = decision_records.list_decisions()
    rows[0]["provenance"] = {
        "basis": "binding-rule",
        "source": "ADR 0006 at 198b652, lines 26 and 41, and Sprawl charter guidance",
        "expert": "b-20261210-1927-1764",
        "action": "Split src into document and plugins with budgets 2100/2700/52",
        "consequence": "Generate dependency rules and rewrite deep imports",
        "recommendation": "Approve the split",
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
    assert decision("next") is None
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


def test_brief_decision_reuses_queue_across_desk_rotation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import briefs, decision_queue, decisions_cli

    host = Herdr()
    host.panes = {"desk:p1": ("oversee", "idle", "oversee", "")}
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(decision_queue, "make_runner", lambda *_a, **_kw: host.run)
    monkeypatch.setattr(decisions_cli, "make_runner", lambda *_a, **_kw: host.run)

    def decision(*args: str, now: float = 100) -> str:
        assert cli.main(["decisions", *args], now=now) == 0
        return capsys.readouterr().out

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
    assert host.prompts == ["oversee", "oversee"]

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
    [receipt] = handoffs.list_handoffs()
    assert (receipt.repo, receipt.division) == ("demo-repo", "demo")
    assert all(
        term in receipt.message
        for term in (chosen.title, "Hold publication", "demo/decisions")
    )
    assert chosen.id in {brief.id for brief in briefs.list_briefs()}
    assert cli.main(["handoff", "done", receipt.id], now=103) == 1
    with monkeypatch.context() as lead:
        lead.setenv("AGENT_RUNS_DIVISION", "demo")
        assert cli.main(["handoff", "done", receipt.id], now=103) == 0
    _ = decision("tick", now=104)
    assert chosen.id not in {brief.id for brief in briefs.list_briefs()}
    row = next(row for row in json.loads(decision("list")) if row["id"] == chosen.id)
    assert (row["acknowledged"], row["cleared"]) == (103, 104)
