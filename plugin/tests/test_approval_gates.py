"""Lead review of claimed approval gates before any owner question."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from _decision_helpers import (
    OWNER_GATE_ARGS,
    DecisionCommand,
    Herdr,
    config_file,
    decision_command,
    fake_host,
)
from agent_ops import (
    authority,
    briefs,
    cli,
    decision_records,
    decisions_cli,
    divisions,
    garden_prune,
    handoffs,
)
from agent_ops.commands import TIMED_OUT, CommandResult, Runner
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
    ("workspace", "available", "message"),
    [
        ("demo:ovr", True, "needs the label 'oversee' or 'oversee-runs'"),
        ("oversee", False, "Herdr workspace lookup timed out (0.75 s limit)."),
        ("", True, "is no longer current"),
        ("", False, "Herdr inventory unavailable"),
    ],
)
def test_desk_and_dialog_refusals(
    workspace: str,
    available: bool,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    host: Herdr,
) -> None:
    if workspace:
        monkeypatch.setenv("HERDR_WORKSPACE_ID", workspace)
        monkeypatch.setenv("AGENT_RUNS_MODE", "route")
    divisions.write_json_list(
        decision_records.path_for_decisions(), [JsonObject(id="q-demo", pane="wA:p1")]
    )

    def runner(program: str, *, seconds: float) -> Runner:
        assert (program, seconds) == ("herdr", 0.75)
        return host.run if available else lambda _: CommandResult(TIMED_OUT)

    monkeypatch.setattr(decisions_cli, "make_runner", runner)
    args = ["--basis=binding-rule", *OWNER_GATE_ARGS]
    args += [f"--{name}=checked" for name in decision_records.PROVENANCE_FIELDS]
    for command, options in (("qualify", args), ("answer", ["Reply"])):
        assert cli.main(["decisions", command, "q-demo", *options], now=100) == 1
        assert message in capsys.readouterr().err


@pytest.mark.parametrize("answered", [False, True])
def test_series_engine_legacy_worker_permission_gate(
    host: Herdr, decision: DecisionCommand, *, answered: bool
) -> None:
    host.panes = {}
    source = briefs.add_brief(
        briefs.BriefInput(
            "series-engine",
            "Round 3 charter gate",
            "Bound Codex integrator needs on-request host approval for the pinned charter stamp.",
            repo="series-engine",
        ),
        now=10,
    )
    _ = decision("tick")
    [row] = decision_records.list_decisions()
    row.update(
        active=True,
        provenance={
            "basis": "binding-rule",
            "source": "b-20261211-0425-2833",
            "expert": "Series Engine integrator",
            "action": "Run the pinned charter gate as integrator 01a2633d",
            "consequence": "Writes the exact charter stamp",
            "recommendation": "Approve the host command",
        },
    )
    if answered:
        row.update(answer="Review the gate", answered=11)
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    assert json.loads(decision("next")) is None
    _ = decision("tick", now=112)
    _ = decision("tick", now=113)
    [saved] = decision_records.list_decisions()
    [receipt] = handoffs.list_handoffs(include_done=True)
    assert saved["active"] is False
    assert receipt.division == "series-engine"
    assert source.id in receipt.message
    if answered:
        assert saved["route_receipt"] == receipt.id
        assert "Review the gate" in receipt.message
    else:
        assert saved["review-gate_receipt"] == receipt.id
        assert "owning lead" in receipt.message
        _ = decision(
            "answer", source.id, "Approve", "--evidence=prior ruling", status=1
        )
        _ = decision(
            "qualify",
            source.id,
            "--basis=binding-rule",
            "--source=Codex on-request rules for integrator 01a2633d",
            "--expert=Series Engine lead",
            "--action=Run the pinned charter gate and separate combined CI",
            "--consequence=Writes the charter stamp and produces a separate CI receipt",
            "--recommendation=Keep the hold",
            "--lead-review=b-20261211-1331-304c",
            "--authority=Suite reservation h-20261211-0356-d638 grants no host permission",
            "--equivalent-route=b-20261211-1324-68ef found no verified host runner for both checks",
            "--disposition=division-review",
        )
        _ = decision("tick", now=114)
        assert json.loads(decision("next")) is None
        assert handoffs.list_handoffs(include_done=True) == [receipt]


@pytest.mark.parametrize(
    ("disposition", "authority", "equivalent_route"),
    [
        (
            "division-review",
            "b-20261211-1331-304c: suite reservation grants no host permission",
            "b-20261211-1324-68ef: no verified host operator for the pinned stamp and separate CI",
        ),
        (
            "authorized-route",
            "Lead receipt confirms the normal host operator's scope for the pinned worktree",
            "Runner receipt verifies the same inputs, exact stamp and separate combined CI",
        ),
        (
            "owner-required",
            "Release policy section 4 reserves production publication to the human",
            "Lead receipt confirms all equivalent production routes require the same approval",
        ),
    ],
)
def test_claimed_gate_disposition(
    config: Path,
    host: Herdr,
    decision: DecisionCommand,
    disposition: str,
    authority: str,
    equivalent_route: str,
) -> None:
    config.write_text('[divisions.demo]\nshort = "demo"\n')
    original = (
        "ovr-demo",
        "blocked",
        "demo:ovr",
        "Approve the action?\nEnter to select",
    )
    host.panes = {"wA:p1": original}
    _ = decision("tick")
    [row] = decision_records.list_decisions()
    key = str(row["id"])
    initial_receipts = handoffs.list_handoffs()
    qualification = (
        "--basis=reserved-action"
        if disposition == "owner-required"
        else "--basis=binding-rule",
        "--source=Release policy section 4"
        if disposition == "owner-required"
        else "--source=Codex on-request policy",
        "--expert=Demo lead",
        "--action=Run the exact action",
        "--consequence=Changes the release state",
        "--recommendation=Hold",
    )
    _ = decision("qualify", key, *qualification, status=1)
    review = (
        "--lead-review=Demo lead's disposition brief",
        f"--authority={authority}",
        f"--equivalent-route={equivalent_route}",
        f"--disposition={disposition}",
    )
    for omitted in range(len(review)):
        _ = decision(
            "qualify",
            key,
            *qualification,
            *review[:omitted],
            *review[omitted + 1 :],
            status=1,
        )
    _ = decision(
        "qualify",
        key,
        *qualification,
        review[0],
        "--authority= ",
        *review[2:],
        status=1,
    )
    result = decision("qualify", key, *qualification, *review)
    _ = decision("tick")
    _ = decision("tick")
    current = json.loads(decision("next"))
    [saved] = decision_records.list_decisions()
    assert saved["provenance"]["disposition"] == disposition
    if disposition == "owner-required":
        assert "owner queue" in result
        assert current["id"] == key
        assert handoffs.list_handoffs() == initial_receipts
    else:
        assert current is None
        assert "owner queue" not in result
        purpose = (
            "review-authorized-route"
            if disposition == "authorized-route"
            else "review-gate"
        )
        receipt = next(
            h for h in handoffs.list_handoffs() if h.id == saved[f"{purpose}_receipt"]
        )
        assert receipt.division == "demo"
        recovery = next(h for h in handoffs.list_handoffs() if receipt.id in h.message)
        assert {h.id for h in handoffs.list_handoffs()} == {
            *(h.id for h in initial_receipts),
            receipt.id,
            recovery.id,
        }
        assert recovery.division == "oversee"
        _ = decision("answer", key, "Approve", "--evidence=prior ruling", status=1)

    host.panes["wA:p1"] = (*original[:3], "Approve a broader action?\nEnter to select")
    _ = decision("qualify", key, *qualification, *review, status=1)
    _ = decision("tick")
    assert json.loads(decision("next")) is None
    revised = next(row for row in decision_records.list_decisions() if row["id"] != key)
    assert revised.get("provenance") is None


@pytest.mark.parametrize("owner_class", [None, "spend", "sprawl-beyond-remit"])
@pytest.mark.parametrize("source", ["live", "archived", "archived-id", "lead"])
def test_cited_owner_answer_needs_a_matching_record(
    decision: DecisionCommand,
    monkeypatch: pytest.MonkeyPatch,
    owner_class: str | None,
    source: str,
) -> None:
    monkeypatch.setenv("AGENT_OPS_DIVISION", "ap")
    monkeypatch.setenv("AGENT_RUNS_MODE", "route")
    evidence = briefs.add_brief(
        briefs.BriefInput("general", "Ruling", "Approve", "info")
    )
    target = briefs.add_brief(briefs.BriefInput("ap", "Parser redesign", "Approve"))
    if owner_class is not None:
        tier = "lead" if source == "lead" else "owner"
        answered = JsonObject(
            id="d-owner",
            kind="question",
            answer="Approve the parser redesign",
            answered=10,
            ruling_evidence=evidence.id,
            approval=authority.receipt(owner_class, tier, tier, evidence.id, 10),
        )
        divisions.write_json_list(decision_records.path_for_decisions(), [answered])
    if source.startswith("archived"):
        _ = garden_prune.run_upkeep(divisions.state_path(), now=10**10)
        assert not decision_records.list_decisions()
    reference = "d-owner" if source == "archived-id" else evidence.id
    out = decision(
        "close", target.id, "--class=sprawl-beyond-remit", f"--evidence={reference}"
    )
    assert "approved: lead ap" in out
    approved = owner_class == "sprawl-beyond-remit" and source != "lead"
    assert ("enforce would refuse" in out) is not approved
