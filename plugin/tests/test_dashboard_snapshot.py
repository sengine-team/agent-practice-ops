from __future__ import annotations

from dataclasses import asdict

import pytest
from agent_ops import dispatch_queue_mutations, dispatch_queue_store
from agent_ops.dashboard_snapshot import DashboardSnapshot
from agent_ops.dispatch_queue_rows import CorruptError, QueuedDispatch


def test_snapshot_preserves_last_good_and_filters_before_limiting():
    snapshot = DashboardSnapshot()
    snapshot.observe(
        "herdr",
        {
            "divisions": [{"id": "practice", "label": "Practice"}],
            "workers": [
                {"id": "w:p3", "division": "practice", "label": "Loop"},
                {"id": "w:p1", "division": "other", "label": "Loop"},
                {
                    "id": "w:p2",
                    "division": "practice",
                    "label": "LOOP",
                    "argv": "private",
                },
            ],
        },
        100,
    )

    page = snapshot.read(
        "workers", None, {"division": "practice", "q": "loop", "limit": "1"}, 103
    )
    assert page["data"]["total"] == 2
    assert [item["id"] for item in page["data"]["items"]] == ["w:p2"]
    assert "argv" not in page["data"]["items"][0]
    assert page["sources"]["herdr"] == {
        "state": "ready",
        "observed_at": "1970-01-01T00:01:40Z",
        "reason": None,
    }
    snapshot.fail("herdr", "unavailable")
    stale = snapshot.read("workers", None, {}, 104)
    assert stale["sources"]["herdr"]["state"] == "stale"
    assert stale["data"]["total"] == 3

    unmeasured = snapshot.read("runs", None, {}, 104)
    assert unmeasured["sources"]["runs"]["state"] == "loading"
    assert unmeasured["data"]["total"] is None
    snapshot.observe("runs", {"runs": []}, 104)
    measured = snapshot.read("runs", None, {}, 104)
    assert measured["sources"]["runs"]["state"] == "ready"
    assert measured["data"]["total"] == 0


def test_snapshot_stays_ready_until_the_next_scheduled_collection():
    snapshot = DashboardSnapshot()
    snapshot.observe("runs", {"runs": []}, 100)
    assert snapshot.read("runs", None, {}, 145)["sources"]["runs"]["state"] == "ready"
    assert snapshot.read("runs", None, {}, 146)["sources"]["runs"]["state"] == "stale"


def test_decision_list_order_and_attested_detail():
    snapshot = DashboardSnapshot()
    queued = {
        "id": "q2",
        "tier": "owner-required",
        "question": "Pick an option",
        "active": True,
        "created_at": 90,
        "choices": [{"id": "unattested"}],
        "provenance": {"evidence": "private"},
    }
    second = {"id": "q1", "tier": "division-review", "created_at": 20}
    choices = {"q2": [{"id": "c1", "label": "Use first option", "private": "secret"}]}
    snapshot.observe("decisions", {"decisions": [queued, second]}, 100, choices=choices)

    page = snapshot.read("decisions", None, {"limit": "1"}, 100)
    assert [row["id"] for row in page["data"]["items"]] == ["q2"]
    assert page["data"]["tier_counts"]["division-review"] == 1
    assert "choices" not in page["data"]["items"][0]
    detail = snapshot.read("decisions", "q2", {}, 100)["data"]
    assert detail["item"]["choices"] == [{"id": "c1", "label": "Use first option"}]
    assert detail["item"]["created_at"] == "1970-01-01T00:01:30Z"
    assert detail["allowed_actions"] == []
    assert "provenance" not in detail["item"]
    assert (
        snapshot.read("overview", None, {}, 100)["data"]["active_decision_id"] == "q2"
    )
    assert snapshot.read("decisions", "missing", {}, 100) is None


def test_overview_uses_one_clock_and_keeps_unknown_counts():
    calls = []

    def usage(filters, now):
        calls.append((filters, now))
        return {"totals": {"input_tokens": 0}}

    snapshot = DashboardSnapshot(usage)
    snapshot.observe("usage", {}, 99)
    overview = snapshot.read("overview", None, {}, 100)
    assert calls == [({"window": "24h"}, 100)]
    assert overview["as_of"] == "1970-01-01T00:01:40Z"
    assert overview["data"]["usage_24h"] == {"input_tokens": 0}
    assert overview["data"]["counts"]["workers"] is None
    assert overview["capabilities"] == {"writes": False}


def test_queue_corruption_read_preserves_original_and_last_good(tmp_path, monkeypatch):
    path = tmp_path / "dispatch-queue.json"
    monkeypatch.setattr(dispatch_queue_store, "queue_file", lambda: path)
    monkeypatch.setattr(dispatch_queue_mutations, "queue_file", lambda: path)
    old = QueuedDispatch("q-old", 100, "repo", "task", "build", "practice", priority=2)
    urgent = QueuedDispatch(
        "q-urgent", 120, "repo", "task", "build", "practice", priority=0
    )
    dispatch_queue_store.enqueue(old)
    dispatch_queue_store.enqueue(urgent)

    initial = dispatch_queue_store.entries(200, read_only=True)
    assert [entry.id for entry in initial] == ["q-urgent", "q-old"]
    snapshot = DashboardSnapshot()
    snapshot.observe("queue", {"queue": [asdict(entry) for entry in initial]}, 200)

    path.write_bytes(b"{broken")
    before = sorted(tmp_path.iterdir())
    with pytest.raises(CorruptError):
        dispatch_queue_store.entries(201, read_only=True)
    snapshot.fail("queue", "corrupt")
    assert path.read_bytes() == b"{broken"
    assert sorted(tmp_path.iterdir()) == before
    page = snapshot.read("queue", None, {}, 201)
    assert page["sources"]["queue"]["state"] == "stale"
    assert [row["id"] for row in page["data"]["items"]] == ["q-urgent", "q-old"]
