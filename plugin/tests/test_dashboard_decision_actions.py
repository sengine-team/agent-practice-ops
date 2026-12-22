"""Replay dashboard answers through the native qualified-decision ledger."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from uuid import uuid4

from _decision_helpers import OWNER_GATE_ARGS, decision_command
from agent_ops import (
    briefs,
    dashboard_actions,
    decision_records,
    divisions,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_staff_choices_drive_live_dashboard_answer_and_archive_replay(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    brief = briefs.add_brief(
        briefs.BriefInput("practice", "Choose the release scope", "Choose one scope."),
        now=10,
    )
    decision = decision_command(capsys)
    _ = decision(
        "qualify",
        brief.id,
        "--basis=binding-rule",
        "--source=verified scope",
        "--expert=Staff review",
        "--action=release scope",
        "--consequence=selected scope is routed",
        "--recommendation=choose one",
        *OWNER_GATE_ARGS,
        "--choice",
        "draft",
        "Approve the draft only.",
        "--choice",
        "all",
        "Approve the full release.",
    )
    [row] = decision_records.list_decisions()
    assert decision_records.qualify(brief.id, row["provenance"])
    assert decision_records.list_decisions()[0]["staff_choices"]
    row["active"] = True
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    stale = JsonObject(row)
    stale["provenance"] = JsonObject(row["provenance"], recommendation="different")

    root = divisions.state_path()
    divisions.write_json_list(decision_records.path_for_decisions(), [stale])
    live = dashboard_actions.LiveStores(root)
    assert live.detail("decisions", brief.id) is None
    assert decision_records.qualify(brief.id, stale["provenance"])
    assert live.detail("decisions", brief.id)["item"]["choices"] == []
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    detail = live.detail("decisions", brief.id)
    assert detail is not None
    assert detail["item"] == {
        "id": brief.id,
        "question": "Choose the release scope\n\nChoose one scope.",
        "title": "Choose the release scope",
        "division": "practice",
        "repo": "",
        "choices": [
            {"id": "draft", "label": "Approve the draft only."},
            {"id": "all", "label": "Approve the full release."},
        ],
        "gate": "owner-required",
    }
    payload = {
        "request_id": str(uuid4()),
        "kind": "decision.answer",
        "target_id": brief.id,
        "expected_revision": detail["revision"],
        "input": {"choice_id": "draft"},
    }
    receipt = dashboard_actions.apply(live, payload, actor="owner", now=100)
    [recorded] = decision_records.list_decisions()
    assert recorded["answer"] == "Approve the draft only."
    assert recorded["dashboard_receipts"][receipt.request_id]["fingerprint"]

    archive = root / "archive" / "decisions.jsonl"
    archive.parent.mkdir()
    archive.write_text(json.dumps(recorded) + "\n", encoding="utf-8")
    divisions.write_json_list(decision_records.path_for_decisions(), [])
    assert (
        dashboard_actions.apply(
            dashboard_actions.LiveStores(root), payload, actor="owner", now=200
        )
        == receipt
    )
