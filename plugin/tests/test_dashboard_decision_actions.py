"""Replay dashboard answers through the native qualified-decision ledger."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from _decision_helpers import OWNER_GATE_ARGS, config_file, decision_command
from agent_ops import (
    briefs,
    dashboard_actions,
    dashboard_snapshot,
    decision_local,
    decision_queue,
    decision_records,
    decision_table,
    divisions,
    garden_prune,
    garden_prune_decisions,
    handoffs,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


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
        "--class=owner-choice",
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
    row["active"] = False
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
        "source": "verified scope",
        "action": "release scope",
        "consequence": "selected scope is routed",
        "recommendation": "choose one",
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


@pytest.fixture
def pending(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[dashboard_actions.LiveStores, str]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    _ = config_file(monkeypatch, tmp_path).write_text(
        '[divisions.practice]\nshort = "ap"\n', encoding="utf-8"
    )
    brief = briefs.add_brief(
        briefs.BriefInput("practice", "Pick a release", "Which release should ship?"),
        now=10,
    )
    _ = decision_command(capsys)(
        "qualify",
        brief.id,
        "--basis=binding-rule",
        "--source=verified scope",
        "--expert=Staff review",
        "--action=release scope",
        "--consequence=chosen release ships",
        "--recommendation=hold",
        "--class=owner-choice",
        *OWNER_GATE_ARGS,
    )
    return dashboard_actions.LiveStores(divisions.state_path()), brief.id


def action(
    live: dashboard_actions.LiveStores, key: str, kind: str
) -> dict[str, object]:
    detail = live.detail("decisions", key)
    assert detail is not None
    return {
        "request_id": str(uuid4()),
        "kind": kind,
        "target_id": key,
        "expected_revision": detail["revision"],
        "input": {"reply" if kind == "decision.answer" else "reason": "Owner response"},
    }


def test_defer_reopen_invalidates_review_and_preserves_receipt(pending) -> None:
    live, key = pending
    first = action(live, key, "decision.defer")
    recorded = dashboard_actions.apply(live, first, actor="owner", now=100)
    assert recorded.state == "deferred"
    assert live.detail("decisions", key) is None
    sample = dashboard_snapshot.DashboardSnapshot()
    dashboard_snapshot.refresh_decisions(sample, 100)
    deferred = sample.read("decisions", None, {"state": "deferred"}, 100)
    assert deferred is not None
    assert [item["id"] for item in deferred["data"]["items"]] == [key]
    waiting = sample.read("decisions", None, {"state": "pending"}, 100)
    assert waiting is not None
    assert waiting["data"]["total"] == 0
    assert "Reopened 1" in decision_table.reopen("practice")
    second = action(live, key, "decision.defer")
    assert second["expected_revision"] != first["expected_revision"]
    with pytest.raises(dashboard_actions.ActionError, match="target changed"):
        dashboard_actions.apply(
            live, {**first, "request_id": str(uuid4())}, actor="owner", now=200
        )
    assert dashboard_actions.apply(live, first, actor="owner", now=200) == recorded
    later = dashboard_actions.apply(live, second, actor="owner", now=201)
    assert later.request_id != recorded.request_id
    (row,) = decision_records.current_rows()
    row["dashboard_dispositions"][later.request_id]["handoff_id"] = "h-routed"
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    assert (
        dashboard_actions.lookup(live, later.request_id, actor="owner").routing_status
        == "routed"
    )
    assert (
        dashboard_actions.lookup(
            live, recorded.request_id, actor="owner"
        ).routing_status
        == "recorded"
    )


@pytest.mark.parametrize("kind", ["decision.close", "decision.defer"])
def test_dashboard_disposition_routes_once_after_retry(pending, kind: str) -> None:
    live, key = pending
    receipt = dashboard_actions.apply(
        live, action(live, key, kind), actor="owner", now=100
    )
    prune = garden_prune_decisions.prune_decisions(
        divisions.state_path(), 101, garden_prune.PrunePolicy(retention_days=0), None
    )
    assert prune.archived == 0
    assert decision_queue.tick(101) is False
    (row,) = decision_records.current_rows()
    entry = row["dashboard_dispositions"][receipt.request_id]
    handoff_id = entry["handoff_id"]
    assert handoff_id
    entry["handoff_id"] = ""
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    assert decision_queue.tick(102) is False
    (routed,) = [
        item
        for item in handoffs.list_handoffs("practice", include_done=True)
        if item.id == handoff_id
    ]
    (row,) = decision_records.current_rows()
    assert row["dashboard_dispositions"][receipt.request_id]["handoff_id"] == routed.id


@pytest.mark.parametrize(
    "kind", ["decision.answer", "decision.close", "decision.defer"]
)
def test_action_and_native_reply_compete(pending, kind: str) -> None:
    live, key = pending
    payload = action(live, key, kind)
    (row,) = decision_records.current_rows()
    row["active"] = True
    divisions.write_json_list(decision_records.path_for_decisions(), [row])

    def commit() -> bool:
        try:
            _ = dashboard_actions.apply(live, payload, actor="owner", now=100)
        except dashboard_actions.ActionError as error:
            if error.code == "already_decided":
                return False
            raise
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        dashboard = pool.submit(commit)
        presenter = pool.submit(
            decision_local.answer_refusal,
            key,
            "Presenter response",
            decision_local.Ruling(),
            now=100,
        )
        assert dashboard.result() == bool(presenter.result())
    (row,) = decision_records.current_rows()
    if dashboard.result():
        assert row["dashboard_receipts"][payload["request_id"]]
        if kind == "decision.close":
            assert row.get("cleared") == 100
            assert "answer" not in row
            assert "approval" not in row
    else:
        assert row["answer"] == "Presenter response"
        assert not row.get("dashboard_receipts")


def test_dashboard_answer_gets_own_route_after_inspection(pending) -> None:
    live, key = pending
    (row,) = decision_records.current_rows()
    old_route = f"h-{key}-route"
    row.update(route_receipt=old_route, delivered=50, acknowledged=60)
    divisions.write_json_list(decision_records.path_for_decisions(), [row])
    receipt = dashboard_actions.apply(
        live, action(live, key, "decision.answer"), actor="owner", now=100
    )
    assert (
        dashboard_actions.lookup(live, receipt.request_id, actor="owner").routing_status
        == "recorded"
    )

    _ = decision_queue.tick(101)
    (recorded,) = decision_records.current_rows()
    assert recorded["inspection_route_receipt"] == old_route
    assert recorded["route_receipt"] == f"h-{key}-dashboard-answer-{receipt.request_id}"
    assert (
        dashboard_actions.lookup(live, receipt.request_id, actor="owner").routing_status
        == "routed"
    )


def test_stale_duplicate_cannot_hide_a_live_owner_question(pending) -> None:
    live, key = pending
    (current,) = decision_records.current_rows()
    stale = JsonObject(current, id="b-stale-copy", active=True)
    divisions.write_json_list(decision_records.path_for_decisions(), [stale, current])
    snapshot = dashboard_snapshot.DashboardSnapshot()
    dashboard_snapshot.refresh_decisions(snapshot, 100)
    listed = snapshot.read("decisions", None, {"state": "pending"}, 100)
    assert listed is not None
    assert [item["id"] for item in listed["data"]["items"]] == [key]
    recorded = dashboard_actions.apply(
        live, action(live, key, "decision.answer"), actor="owner", now=100
    )
    assert recorded.state == "recorded"
