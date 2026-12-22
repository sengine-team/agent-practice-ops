"""Preview only evidence-backed changes to historical worker receipts."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from agent_ops import brief_list_view, brief_records, cli
from agent_ops.jsontypes import JsonObject, is_list, loads_object

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_SHA = "a" * 40
_GATE = brief_records.Brief(
    "b1",
    "example",
    "gate: pass d1",
    f"commit: {_SHA}",
    "info",
    1,
    repo="repo",
    run_id="d1",
)


def test_reconciliation_guardrails() -> None:
    evidence = brief_records.WorkEvidence(
        frozenset({"b2"}), frozenset({("example", "h1")})
    )
    items = [
        _GATE,
        replace(_GATE, id="b2", resolved=4),
        replace(_GATE, id="b3", severity="blocker"),
        replace(_GATE, id="b4", severity="decision"),
        replace(_GATE, id="b5", work="action"),
        replace(_GATE, id="b6", handoff_id="h1"),
        replace(_GATE, id="b7", handoff_id="missing"),
        replace(_GATE, id="b8", summary="pass title only"),
        replace(_GATE, id="b9", merged_into="b1"),
        replace(_GATE, id="b10", merged_into="missing"),
        replace(_GATE, id="b11", summary=f"commit: {_SHA}\nFollow-up required"),
        replace(_GATE, id="b12", run_id="wrong"),
        replace(_GATE, id="b13", repo="wrong"),
    ]
    view = brief_list_view.list_format.ListView(json_out=True, limit=0)
    report = loads_object(
        brief_list_view.reconcile(
            items, evidence, {("example", "d1"): "/work/repo"}, view
        )
    )
    assert report is not None
    assert report["counts"] == {
        "open": 4,
        "history": 1,
        "review": 6,
        "superseded": 1,
        "linked": 1,
    }


def test_reconcile_reads_once_without_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("AGENT_OPS_DIVISION", raising=False)
    root = tmp_path / "agent-ops"
    (root / "briefs").mkdir(parents=True)
    source = root / "briefs/example.json"
    _ = source.write_text(
        json.dumps(
            [_GATE.to_dict(), replace(_GATE, id="b2", severity="decision").to_dict()]
        )
    )
    _ = (root / "dispatch-worktrees.json").write_text(
        json.dumps(
            [
                {
                    "status": "merged",
                    "dispatch_id": "d1",
                    "division": "example",
                    "repo": "/work/repo",
                }
            ]
        )
    )
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert cli.main(["brief", "reconcile", "--limit", "1", "--json"]) == 0
    output = loads_object(capsys.readouterr().out)
    assert output is not None
    assert output["counts"] == {"history": 1, "open": 1}
    page = output["briefs"]
    assert is_list(page)
    assert len(page) == 1
    assert isinstance(page[0], JsonObject)
    assert page[0]["id"] == "b1"
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
