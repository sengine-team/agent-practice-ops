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
            "wO:p1": ("oversee-live", "idle", "oversee", ""),
        }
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
                        "revision": 10,
                        "completion_seq": 1,
                    }
                    for pane, (name, status, label, _) in self.panes.items()
                ]
                return CommandResult(0, json.dumps({"result": {"agents": rows}}))
            case ["workspace", "list"]:
                rows = [
                    {"workspace_id": label, "label": label}
                    for label in sorted({data[2] for data in self.panes.values()})
                ]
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
        basis="binding-rule",
        source="Release policy §2",
        expert="Release lead",
        action="Publish v1",
        consequence="Publishes to production",
        recommendation="Hold",
    )
    provenance[name] = value
    assert not decision_records.qualify("q-demo", provenance)
    assert decision_records.list_decisions() == [row]


def test_tick_reopens_and_routes_two_questions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_ops import decision_queue, decision_records, decisions_cli, divisions

    config = tmp_path / "config" / "agent-ops"
    config.mkdir(parents=True)
    (config / "config.toml").write_text('[divisions.demo]\nshort = "demo"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    host = Herdr()
    monkeypatch.setattr(decision_queue, "make_runner", lambda *_a, **_kw: host.run)
    monkeypatch.setattr(decisions_cli, "make_runner", lambda *_a, **_kw: host.run)

    def decision(*args: str, now: float | None = None, status: int = 0) -> str:
        assert cli.main(["decisions", *args], now=now) == status
        return capsys.readouterr().out

    def current() -> dict[str, object]:
        return json.loads(decision("next"))

    def routes(title: str, *, include_done: bool = False) -> list[handoffs.Handoff]:
        return [
            h
            for h in handoffs.list_handoffs(include_done=include_done)
            if title in h.title
        ]

    _ = decision("tick", now=100)
    observed = {row["pane"]: row for row in json.loads(decision("list"))}
    first_id = observed["wA:p1"]["id"]
    second_id = observed["wA:p3"]["id"]
    assert json.loads(decision("next")) is None
    assert len(routes("Review Herdr question")) == 2
    assert {h.division for h in routes("Review Herdr question")} == {"demo"}
    assert {h.division for h in routes("Help demo recover")} == {"oversee"}
    assert host.prompts == []

    legacy = decision_records.list_decisions()
    legacy[0]["active"] = True
    divisions.write_json_list(decision_records.path_for_decisions(), legacy)
    assert json.loads(decision("next")) is None
    _ = decision("tick", now=100)
    assert decision_records.list_decisions()[0]["active"] is False

    def qualify(key: str, basis: str, source: str, *, status: int = 0) -> None:
        _ = decision(
            "qualify",
            key,
            "--basis",
            basis,
            "--source",
            source,
            "--expert",
            "Demo release lead",
            "--action",
            "Publish the named revision",
            "--consequence",
            "Publishes externally",
            "--recommendation",
            "Wait",
            status=status,
        )

    _ = decision("answer", first_id, "Covered", "--evidence", "prior ruling", status=1)
    qualify(first_id, "binding-rule", " ", status=1)
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    qualify(first_id, "binding-rule", "Project charter section 4", status=1)
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    qualify(first_id, "binding-rule", "Project charter section 4")
    qualify(second_id, "owner-record", "h-20261210-1544-64fe")
    _ = decision("verify", first_id)
    _ = decision("tick", now=101)
    first = current()
    assert first["pane"] == "wA:p1"
    assert first["provenance"]["source"] == "Project charter section 4"
    assert len(routes("Review Herdr question")) == 2
    assert len(routes("Help demo recover")) == 3
    assert host.prompts == ["oversee-live"]
    assert current() == first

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
    assert second["id"] != first["id"]
    assert second["pane"] == "wA:p3"
    proposal = "machine-configuration-common:agents/projects/oxipng-pybind.md (proposal 1151804)"
    py_pi = "Direct pushes are allowed after checking for publication. Each production PyPI release needs fresh owner approval."
    evidence = "h-20261210-1544-64fe"
    _ = decision(
        "answer",
        str(second["id"]),
        py_pi,
        "--evidence",
        evidence,
        "--knowledge",
        proposal,
    )
    _ = decision("tick", now=104)
    assert json.loads(decision("next")) is None
    answer_routes = routes("Owner answer")
    assert len(answer_routes) == 2

    first_route = next(h for h in answer_routes if first_id in h.title)
    assert nona in first_route.message
    assert any(proposal in h.message and py_pi in h.message for h in answer_routes)
    assert cli.main(["handoff", "done", first_route.id], now=105) == 1
    monkeypatch.setenv("AGENT_OPS_DIVISION", "demo")
    assert cli.main(["handoff", "done", first_route.id], now=105) == 0
    monkeypatch.delenv("AGENT_OPS_DIVISION")
    _ = capsys.readouterr()
    first_source = host.panes["wA:p1"]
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

    host.panes["wA:p1"] = first_source
    _ = decision("tick", now=108)
    _ = decision("tick", now=109)
    stale = routes("stale owner dialog")
    assert len(stale) == 1
    assert str(first["id"]) in stale[0].title
    assert json.loads(decision("next")) is None

    host.panes["wA:p1"] = (*first_source[:3], "A different scope?\nEnter to select")
    _ = decision("tick", now=110)
    assert json.loads(decision("next")) is None
    revised = next(
        row["id"]
        for row in json.loads(decision("list"))
        if row["pane"] == "wA:p1" and row["id"] != first_id
    )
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
