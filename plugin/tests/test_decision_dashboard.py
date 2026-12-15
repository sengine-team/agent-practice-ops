"""Unit and CLI tests for the waiting-decisions dashboard."""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cli,
    decision_dashboard,
    decision_records,
    divisions,
    handoffs,
)
from agent_ops.brief_records import Brief, BriefInput
from agent_ops.decision_dashboard import (
    DashboardOptions,
    WatchRuntime,
    build_snapshot,
    format_age,
    render_json,
    render_text,
    run,
)
from agent_ops.handoff_records import Handoff, HandoffInput
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

_NOW = 1_800_000_000.0
_HOUR = 3600.0


def _owner_choice_provenance(source: str = "b-src") -> JsonObject:
    return JsonObject(
        basis="owner-choice",
        expert="worker-a",
        source=source,
        action="Choose option A or B",
        consequence="Determines rollout shape",
        recommendation="Option A",
    )


def _gate_provenance(disposition: str, source: str = "b-src") -> JsonObject:
    return JsonObject(
        basis="binding-rule",
        expert="worker-b",
        source=source,
        action="Approve gated action",
        consequence="Changes live host",
        recommendation="Proceed after proof",
        lead_review="b-lead",
        authority="approval-authority row",
        equivalent_route="none",
        disposition=disposition,
    )


def _brief(
    bid: str,
    division: str,
    title: str,
    *,
    created: float,
    repo: str = "",
    summary: str = "details",
) -> Brief:
    return Brief(
        id=bid,
        division=division,
        title=title,
        summary=summary,
        severity="decision",
        created=created,
        repo=repo,
    )


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (-5, "0s"),
        (0, "0s"),
        (45, "45s"),
        (60, "1m"),
        (3540, "59m"),
        (3600, "1h"),
        (5700, "1h 35m"),
        (86400, "1d"),
        (97200, "1d 3h"),
    ],
)
def test_format_age(seconds: int, expected: str) -> None:
    assert format_age(seconds) == expected


def test_build_snapshot_groups_all_four_tiers_and_excludes_resolved() -> None:
    owner_handoff = Handoff(
        id="h-20261215-1517-3fc6",
        division="agent-practice",
        title="Owner request: waiting-decisions dashboard",
        message="Owner requested dashboard",
        created=_NOW - 5 * _HOUR,
    )
    answer_handoff = Handoff(
        id="h-20261215-1200-abcd",
        division="sys",
        title="Owner answer (b-done)",
        message="Proceed",
        created=_NOW - 6 * _HOUR,
    )
    open_briefs = [
        _brief(
            "b-active",
            "sys",
            "Choose rollout window",
            created=_NOW - 30 * _HOUR,
            repo="ops",
        ),
        _brief(
            "b-queued",
            "books",
            "Approve cover style",
            created=_NOW - 2 * _HOUR,
            repo="cat",
        ),
        _brief(
            "b-qual",
            "sys",
            "Approve live herdr-layout rollout",
            created=_NOW - 5700,
            repo="herdr",
        ),
        _brief(
            "b-lead",
            "media",
            "Verify Sprawl carve-out",
            created=_NOW - _HOUR,
            repo="vid",
        ),
        _brief(
            "b-old",
            "themes",
            "Aged unqualified brief",
            created=_NOW - 30 * _HOUR,
            repo="narnia",
        ),
        _brief("b-unseen", "sys", "Unobserved brief", created=_NOW - 300, repo="embed"),
        Brief(
            id="b-info",
            division="sys",
            title="Routine info",
            summary="ok",
            severity="info",
            created=_NOW - 60,
        ),
    ]
    rows = [
        JsonObject(
            id="b-active",
            source="brief",
            kind="question",
            division="sys",
            active=True,
            provenance=_owner_choice_provenance("h-20261215-1517-3fc6"),
        ),
        JsonObject(
            id="b-queued",
            source="brief",
            kind="question",
            division="books",
            provenance=_gate_provenance("owner-required", "h-20261215-1200-abcd"),
        ),
        JsonObject(id="b-qual", source="brief", kind="question", division="sys"),
        JsonObject(
            id="b-lead",
            source="brief",
            kind="question",
            division="media",
            provenance=_gate_provenance("division-review"),
        ),
        JsonObject(
            id="q-routed",
            kind="question",
            division="books",
            repo="library",
            title="Herdr prompt waiting on lead",
            seen=_NOW - 1800,
            review_receipt="h-q-routed-review",
        ),
        JsonObject(id="b-old", source="brief", kind="question", division="themes"),
        JsonObject(
            id="b-orphan",
            source="brief",
            kind="question",
            division="sys",
            title="Brief already closed",
            seen=_NOW - 600,
        ),
        JsonObject(id="q-unrouted", kind="unknown", division="sys", seen=_NOW - 900),
        JsonObject(
            id="q-recovery",
            kind="trust",
            division="sys",
            seen=_NOW - 1200,
            route_receipt="h-r1",
            **{"recovery-oversee_receipt": "h-rec1"},
        ),
        JsonObject(
            id="q-stale-ans",
            kind="question",
            division="sys",
            seen=_NOW - 4000,
            answer="yes",
            acknowledged=_NOW - 2000,
            reappeared=_NOW - 1000,
        ),
        JsonObject(id="b-cleared", source="brief", kind="question", cleared=_NOW - 10),
        JsonObject(
            id="b-local",
            source="brief",
            kind="question",
            local_disposition={"brief": "b-i", "scope": "expired-monitor"},
        ),
        JsonObject(id="b-answered", source="brief", kind="question", answer="approved"),
    ]

    snap = build_snapshot(rows, open_briefs, [owner_handoff, answer_handoff], _NOW)
    assert snap.counts == {
        "owner-required": 2,
        "oversee-qualification": 1,
        "division-review": 2,
        "unrouted/stale": 6,
    }
    assert snap.total_waiting == 11
    assert snap.owner_initiated_count == 1

    by_tier = {group.tier: list(group.items) for group in snap.tiers}
    assert [item.id for item in by_tier["owner-required"]] == ["b-active", "b-queued"]
    assert by_tier["owner-required"][0].active is True
    assert by_tier["owner-required"][0].stale is True
    assert by_tier["owner-required"][0].owner_initiated is True
    assert by_tier["owner-required"][1].owner_initiated is False

    assert [item.id for item in by_tier["oversee-qualification"]] == ["b-qual"]
    assert by_tier["oversee-qualification"][0].age == "1h 35m"
    assert (
        "agent-ops decisions qualify b-qual"
        in by_tier["oversee-qualification"][0].next_action
    )

    assert {item.id for item in by_tier["division-review"]} == {"b-lead", "q-routed"}
    assert {item.id for item in by_tier["unrouted/stale"]} == {
        "b-old",
        "b-unseen",
        "b-orphan",
        "q-unrouted",
        "q-recovery",
        "q-stale-ans",
    }

    rendered = render_text(snap)
    assert "== Owner Required (2) ==" in rendered
    assert "[ACTIVE] [OWNER] [STALE] b-active" in rendered
    assert "== Oversee Qualification (1) ==" in rendered
    assert "== Division Review (2) ==" in rendered
    assert "== Unrouted / Stale (6) ==" in rendered


def test_ordering_prioritizes_owner_initiated_then_oldest_and_respects_limit() -> None:
    open_briefs = [
        _brief("b-new-bg", "sys", "Background newer", created=_NOW - 600),
        _brief("b-old-bg", "sys", "Background older", created=_NOW - 3600),
        _brief(
            "b-owner-req", "sys", "Owner request: prioritize me", created=_NOW - 120
        ),
    ]
    rows = [
        JsonObject(id="b-new-bg", source="brief", kind="question", division="sys"),
        JsonObject(id="b-old-bg", source="brief", kind="question", division="sys"),
        JsonObject(id="b-owner-req", source="brief", kind="question", division="sys"),
    ]
    snap = build_snapshot(rows, open_briefs, [], _NOW, DashboardOptions(limit=2))
    group = next(g for g in snap.tiers if g.tier == "oversee-qualification")
    assert group.count == 3
    assert group.shown == 2
    assert group.omitted == 1
    assert [item.id for item in group.items] == ["b-owner-req", "b-old-bg"]
    assert "... +1 more in oversee-qualification" in render_text(snap)

    full_snap = build_snapshot(
        rows, open_briefs, [], _NOW, DashboardOptions(show_all=True)
    )
    full_group = next(g for g in full_snap.tiers if g.tier == "oversee-qualification")
    assert [item.id for item in full_group.items] == [
        "b-owner-req",
        "b-old-bg",
        "b-new-bg",
    ]


def test_empty_dashboard_renders_clean_summary() -> None:
    snap = build_snapshot([], [], [], _NOW)
    assert snap.total_waiting == 0
    assert render_text(snap).endswith("No waiting decisions.")
    payload = json.loads(render_json(snap))
    assert payload["schema_version"] == 1
    assert payload["total_waiting"] == 0
    assert len(payload["tiers"]) == 4


def test_cli_dashboard_text_json_division_filter_and_stale_hours(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "config" / "agent-ops" / "config.toml"
    cfg.parent.mkdir(parents=True)
    _ = cfg.write_text(
        '[divisions.agent-practice]\nshort = "ap"\n[divisions.sys]\nshort = "sys"\n'
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.parent.parent))
    monkeypatch.setattr("time.time", lambda: _NOW)

    h = handoffs.add_handoff(
        HandoffInput("agent-practice", "Owner directive: add dashboard", "build it"),
        now=_NOW - 7200,
    )
    b_ap = briefs.add_brief(
        BriefInput(
            "agent-practice",
            "Dashboard review",
            f"Follow-up for {h.id}",
            severity="decision",
            repo="agent-practice-ops",
        ),
        now=_NOW - 7200,
    )
    b_sys = briefs.add_brief(
        BriefInput(
            "sys",
            "Rollout check",
            "Waiting on approval",
            severity="decision",
            repo="ops",
        ),
        now=_NOW - 300,
    )
    divisions.write_json_list(
        decision_records.path_for_decisions(),
        [
            JsonObject(
                id=b_ap.id, source="brief", kind="question", division="agent-practice"
            ),
            JsonObject(id=b_sys.id, source="brief", kind="question", division="sys"),
        ],
    )

    assert cli.main(["decisions", "dashboard", "--division", "ap", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["division_filter"] == "agent-practice"
    assert payload["total_waiting"] == 1
    assert payload["owner_initiated_count"] == 1
    qual_items = next(
        t["items"] for t in payload["tiers"] if t["tier"] == "oversee-qualification"
    )
    assert qual_items[0]["id"] == b_ap.id
    assert qual_items[0]["repo"] == "agent-practice-ops"
    assert qual_items[0]["owner_initiated"] is True

    assert cli.main(["decisions", "dashboard", "--stale-hours", "1"]) == 0
    out = capsys.readouterr().out
    assert "== Oversee Qualification (1) ==" in out
    assert "== Unrouted / Stale (1) ==" in out
    assert b_ap.id in out
    assert b_sys.id in out


def test_watch_mode_streams_ndjson_and_tty_text_until_interrupt() -> None:
    b = briefs.add_brief(
        BriefInput(
            "sys", "Owner request: approve live deploy", "Ready", severity="decision"
        ),
        now=_NOW - 60,
    )
    divisions.write_json_list(
        decision_records.path_for_decisions(),
        [JsonObject(id=b.id, source="brief", kind="question", division="sys")],
    )

    def _run_two_ticks(*, json_out: bool, is_tty: bool) -> list[str]:
        parser = argparse.ArgumentParser()
        decision_dashboard.register(parser)
        argv = ["--watch", "--interval", "2"]
        if json_out:
            argv.append("--json")
        args = parser.parse_args(argv)
        outputs: list[str] = []
        sleeps: list[float] = []
        flushes = 0
        ticks = iter((_NOW + 60.0,))

        def fake_flush() -> None:
            nonlocal flushes
            flushes += 1

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) >= 2:
                raise KeyboardInterrupt

        rc = run(
            args,
            _NOW,
            outputs.append,
            (decision_records.list_decisions, briefs.list_briefs),
            runtime=WatchRuntime(
                sleep=fake_sleep,
                clock=lambda: next(ticks),
                flush=fake_flush,
                is_tty=is_tty,
            ),
        )
        assert rc == 0
        assert sleeps == [2.0, 2.0]
        assert flushes == 2
        return outputs

    ndjson_lines = _run_two_ticks(json_out=True, is_tty=False)
    assert len(ndjson_lines) == 2
    first = json.loads(ndjson_lines[0])
    second = json.loads(ndjson_lines[1])
    assert "\n" not in ndjson_lines[0]
    assert second["generated_at"] - first["generated_at"] == 60.0
    assert second["tiers"][1]["items"][0]["age_seconds"] == 120

    tty_frames = _run_two_ticks(json_out=False, is_tty=True)
    assert len(tty_frames) == 2
    assert tty_frames[0].startswith("\x1b[2J\x1b[H")
    assert "age=1m" in tty_frames[0]
    assert "age=2m" in tty_frames[1]

    plain_frames = _run_two_ticks(json_out=False, is_tty=False)
    assert not plain_frames[0].startswith("\x1b[")
    assert plain_frames[1].startswith("\nWaiting Decisions Dashboard")


def test_stage_scoped_recovery_legacy_provenance_and_owner_edge_cases() -> None:
    escalation_handoff = Handoff(
        id="h-20261215-1000-beef",
        division="sys",
        title="Owner approval needed for live rollout",
        message="Agent-initiated escalation awaiting owner sign-off",
        created=_NOW - 3600,
    )
    open_briefs = [
        _brief(
            "b-auth-ok",
            "media",
            "Authorized route with prior review recovery",
            created=_NOW - 600,
        ),
        _brief("b-auth-rec", "media", "Authorized route escalated", created=_NOW - 600),
        _brief(
            "b-legacy", "books", "Legacy gate without review fields", created=_NOW - 600
        ),
        _brief(
            "b-div-stale", "books", "Aged division review", created=_NOW - 30 * _HOUR
        ),
        _brief("b-explicit-owner", "sys", "Explicitly flagged", created=_NOW - 600),
        _brief(
            "b-unseen-nodiv",
            "",
            "Unobserved brief with blank division",
            created=_NOW - 300,
        ),
    ]
    legacy_prov = JsonObject(
        basis="binding-rule",
        expert="worker-c",
        source="b-legacy",
        action="Legacy action",
        consequence="Needs lead review",
        recommendation="Review",
    )
    rows = [
        JsonObject(
            id="b-auth-ok",
            source="brief",
            kind="question",
            division="wrong-div",
            provenance=_gate_provenance("authorized-route", "h-20261215-1000-beef"),
            **{"review-recovery-oversee_receipt": "h-old-stage"},
        ),
        JsonObject(
            id="b-auth-rec",
            source="brief",
            kind="question",
            division="media",
            provenance=_gate_provenance("authorized-route"),
            **{"review-authorized-route-recovery-oversee_receipt": "h-active-stage"},
        ),
        JsonObject(
            id="b-legacy",
            source="brief",
            kind="question",
            division="books",
            provenance=legacy_prov,
        ),
        JsonObject(
            id="b-div-stale",
            source="brief",
            kind="question",
            division="books",
            provenance=_gate_provenance("division-review"),
        ),
        JsonObject(
            id="b-explicit-owner",
            source="brief",
            kind="question",
            division="sys",
            owner_initiated=True,
        ),
        JsonObject(
            id="b-orphan-active",
            source="brief",
            kind="question",
            division="sys",
            active=True,
            seen=_NOW - 600,
            provenance=_owner_choice_provenance(),
        ),
        JsonObject(
            id="q-stale-receipt",
            kind="question",
            division="sys",
            seen=_NOW - 900,
            answer="yes",
            stale_receipt="h-stale-1",
        ),
    ]

    snap = build_snapshot(rows, open_briefs, [escalation_handoff], _NOW)
    items = {item.id: item for group in snap.tiers for item in group.items}

    assert items["b-auth-ok"].tier == "division-review"
    assert items["b-auth-ok"].owner_initiated is False
    assert items["b-auth-ok"].division == "media"
    assert "Lead (media)" in items["b-auth-ok"].next_action

    assert items["b-auth-rec"].tier == "unrouted/stale"
    assert items["b-auth-rec"].reason == "recovery escalated"

    assert items["b-legacy"].tier == "division-review"
    assert items["b-div-stale"].tier == "unrouted/stale"
    assert items["b-div-stale"].reason == "stale division review"

    assert items["b-explicit-owner"].tier == "oversee-qualification"
    assert items["b-explicit-owner"].owner_initiated is True

    assert items["b-orphan-active"].tier == "unrouted/stale"
    assert items["b-orphan-active"].active is False

    assert items["q-stale-receipt"].tier == "unrouted/stale"
    assert items["q-stale-receipt"].reason == "reappeared after answer"

    assert items["b-unseen-nodiv"].division == "general"
    assert "`general`" in items["b-unseen-nodiv"].next_action


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--interval", "0"],
        ["--interval", "-2"],
        ["--interval", "nan"],
        ["--interval", "inf"],
        ["--stale-hours", "0"],
        ["--stale-hours", "nan"],
        ["--stale-hours", "inf"],
        ["--limit", "-1"],
    ],
)
def test_dashboard_parser_rejects_invalid_numeric_flags(bad_args: list[str]) -> None:
    parser = argparse.ArgumentParser()
    decision_dashboard.register(parser)
    with pytest.raises(SystemExit):
        _ = parser.parse_args(bad_args)


def test_cli_json_limit_and_limit_zero(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.time", lambda: _NOW)
    for idx in range(3):
        b = briefs.add_brief(
            BriefInput("sys", f"Decision {idx}", "details", severity="decision"),
            now=_NOW - (idx + 1) * 60,
        )
        rows = decision_records.list_decisions()
        rows.append(
            JsonObject(id=b.id, source="brief", kind="question", division="sys")
        )
        divisions.write_json_list(decision_records.path_for_decisions(), rows)

    assert cli.main(["decisions", "dashboard", "--json", "--limit", "1"]) == 0
    capped = json.loads(capsys.readouterr().out)
    qual = next(t for t in capped["tiers"] if t["tier"] == "oversee-qualification")
    assert qual["count"] == 3
    assert qual["shown"] == 1
    assert qual["omitted"] == 2

    assert cli.main(["decisions", "dashboard", "--json", "--limit", "0"]) == 0
    unlimited = json.loads(capsys.readouterr().out)
    qual_all = next(
        t for t in unlimited["tiers"] if t["tier"] == "oversee-qualification"
    )
    assert qual_all["shown"] == 3
    assert qual_all["omitted"] == 0
