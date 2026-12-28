"""Check projected inventory pages and overview panels."""

from __future__ import annotations

from agent_ops.dashboard_snapshot import DashboardSnapshot
from agent_ops.dashboard_snapshot_rows import list_data, project_rows


def test_decision_counts_include_filtered_matches_beyond_page():
    rows = project_rows(
        "decisions",
        [
            {"id": "a", "title": "Pick", "tier": "owner-required"},
            {"id": "b", "title": "Later", "tier": "owner-required"},
            {"id": "c", "title": "PICK", "tier": "division-review"},
        ],
    )
    page = list_data("decisions", rows, {"q": "pick", "limit": "1"})
    assert page["total"] == 2
    assert [item["id"] for item in page["items"]] == ["a"]
    assert page["tier_counts"] == {
        "owner-required": 1,
        "division-review": 1,
        "oversee-qualification": 0,
        "unrouted/stale": 0,
    }
    page["items"][0]["id"] = "changed"
    assert rows[0]["id"] == "a"


def test_decision_pages_filter_deferred_rows_before_applying_offset():
    rows = project_rows(
        "decisions",
        [
            {"id": "a", "title": "First", "tier": "owner-required", "state": "pending"},
            {
                "id": "b",
                "title": "Deferred",
                "tier": "owner-required",
                "state": "deferred",
            },
            {
                "id": "c",
                "title": "Second",
                "tier": "owner-required",
                "state": "pending",
            },
        ],
    )
    page = list_data(
        "decisions", rows, {"state": "pending", "offset": "1", "limit": "1"}
    )
    assert page["total"] == 2
    assert [item["id"] for item in page["items"]] == ["c"]


def test_unobserved_decision_counts_stay_unknown():
    assert set(list_data("decisions", None, {})["tier_counts"].values()) == {None}
    assert set(list_data("decisions", (), {})["tier_counts"].values()) == {0}


def _glance_snapshot(now: float = 1000) -> DashboardSnapshot:
    snapshot = DashboardSnapshot()
    snapshot.observe(
        "runs",
        {
            "runs": [
                {"id": "r-live", "label": "Sweep", "division": "b", "state": "running"},
                {"id": "r-done", "label": "Old", "division": "b", "state": "done"},
            ]
        },
        now,
    )
    snapshot.observe(
        "dispatches",
        {
            "dispatches": [
                {
                    "id": "d-a",
                    "label": "d-a",
                    "division": "a",
                    "state": "launched",
                    "created_at": now - 600,
                },
                {
                    "id": "d-b",
                    "label": "Build it.",
                    "division": "a",
                    "state": "launched",
                    "created_at": now - 60,
                },
                {
                    "id": "d-w",
                    "label": "Wait.",
                    "division": "b",
                    "state": "waiting on lead",
                    "created_at": now - 30,
                },
            ]
        },
        now,
    )
    snapshot.observe(
        "herdr",
        {
            "divisions": [],
            "workers": [{"id": "w:1", "run_id": "d-b", "state": "working"}],
        },
        now,
    )
    return snapshot


def test_now_building_merges_live_runs_and_active_dispatches_by_division():
    data = _glance_snapshot().read("overview", None, {}, 1000)["data"]
    rows = data["now_building"]
    assert [(r["division"], r["id"]) for r in rows] == [
        ("a", "d-a"),
        ("a", "d-b"),
        ("b", "d-w"),
        ("b", "r-live"),
    ]
    assert [r["state"] for r in rows] == [
        "launched",
        "working",
        "waiting on lead",
        "running",
    ]
    assert rows[0]["label"] == "d-a"
    assert rows[0]["age"] == "10m"
    assert data["now_building_total"] == 4
    assert data["now_building_stale"] == []


def test_now_building_caps_rows_and_reports_the_total():
    snapshot = DashboardSnapshot()
    many = [
        {
            "id": f"d-{i:02}",
            "label": "x",
            "division": "a",
            "state": "launched",
            "created_at": 900,
        }
        for i in range(19)
    ]
    snapshot.observe("dispatches", {"dispatches": many}, 1000)
    data = snapshot.read("overview", None, {}, 1000)["data"]
    assert len(data["now_building"]) == 12
    assert data["now_building_total"] == 19


def test_waiting_on_you_keeps_only_owner_items():
    snapshot = DashboardSnapshot()

    def decision(ident, tier, **extra):
        return {
            "id": ident,
            "title": ident,
            "tier": tier,
            "question": f"{ident}?",
            "age_seconds": 10,
            "age": "10s",
            **extra,
        }

    snapshot.observe(
        "decisions",
        {
            "decisions": [
                decision("b-old", "owner-required", age_seconds=900, age="15m"),
                decision("b-active", "owner-required", active=True),
                decision("b-aged", "owner-required", stale=True, state="pending"),
                decision("b-stale", "owner-required", stale=True),
                decision("b-ineligible", "owner-required", state="triage"),
                decision("b-staff", "oversee-qualification"),
                decision("b-lead", "division-review"),
                decision("b-lost", "unrouted/stale"),
            ]
        },
        1000,
    )
    snapshot.observe(
        "holds",
        {
            "holds": [
                {
                    "id": "h-owner",
                    "target_id": "t",
                    "reason": "Check UI",
                    "authority": "owner",
                    "state": "open",
                    "created_at": 400,
                },
                {"id": "h-lead", "authority": "lead", "state": "open"},
                {"id": "h-gone", "authority": "owner", "state": "released"},
            ]
        },
        1000,
    )
    data = snapshot.read("overview", None, {}, 1000)["data"]
    rows = data["waiting_on_you"]
    assert [(r["id"], r["kind"], r["route"]) for r in rows] == [
        ("b-old", "decision", "decisions"),
        ("b-active", "decision", "decisions"),
        ("b-aged", "decision", "decisions"),
        ("h-owner", "hold", "holds"),
    ]
    assert rows[3]["question"] == "Owner review: Check UI"
    assert rows[3]["age"] == "10m"
    assert data["waiting_on_you_total"] == 4


def test_failed_glance_sources_mark_panels_stale_not_empty():
    snapshot = _glance_snapshot()
    snapshot.fail("dispatches", "unavailable")
    data = snapshot.read("overview", None, {}, 1001)["data"]
    assert data["now_building_stale"] == ["dispatches"]
    assert data["now_building_total"] == 4
    assert data["waiting_on_you_stale"] == ["decisions", "holds"]
