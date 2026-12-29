"""Tests for deterministic context filtering, bounded outputs, garden upkeep, and dispatch labels."""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from _dispatch_helpers import fake_herdr as _fake_herdr
from agent_ops import (
    brief_records,
    briefs,
    cli,
    decision_records,
    dispatch_worker,
    divisions,
    garden,
    garden_prune,
    garden_report,
    handoff_carry,
    handoffs,
    layout,
    list_format,
    oversee_target,
    paths,
    prompt_snapshot,
    rotate_policy,
    standing_desk,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


_DAY = 86400.0


def test_brief_list_context_filtering_oversee_env_dedup_and_caps(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    long_summary = "Line one of details.\n" + ("detailed context " * 14)
    for idx in range(30):
        _ = briefs.add_brief(
            briefs.BriefInput("media", f"Routine log {idx:02d}", long_summary, "info"),
            now=1000.0 + idx,
        )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "media",
            "Dispatched worker ended a turn (demo)",
            "Worker d-hb1 ended a turn without filing a manual brief. Completion is unconfirmed.",
            "info",
            run_id="d-hb1",
        ),
        now=1040.0,
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "media", "Retry storm", "Attempt 1 failed", "blocker", run_id="d-dup"
        ),
        now=1050.0,
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "media", "Retry storm", long_summary, "blocker", run_id="d-dup"
        ),
        now=1060.0,
    )
    _ = briefs.add_brief(
        briefs.BriefInput("ops", "Approve rollout", "Choose canary window", "decision"),
        now=1070.0,
    )
    resolved = briefs.add_brief(
        briefs.BriefInput("media", "Resolved item", "Done already", "blocker"),
        now=900.0,
    )
    _ = briefs.resolve_brief(resolved.id, now=950.0)

    # Open work counts distinct IDs. Matching titles and runs do not resolve blockers.
    assert cli.main(["brief", "list"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 3
    assert "Approve rollout" in lines[0]
    assert "Retry storm" in lines[1]
    assert "Attempt 1 failed" in lines[2]
    assert lines[1].endswith("...")
    assert len(lines[1].split(" — ", 1)[1]) <= list_format.DEFAULT_PREVIEW_CHARS

    monkeypatch.setenv("AGENT_OPS_DIVISION", "media")
    assert cli.main(["brief", "list"]) == 0
    div_lines = capsys.readouterr().out.strip().splitlines()
    assert len(div_lines) == 2
    assert all("Retry storm" in line for line in div_lines)

    # Unclassified info and heartbeats remain discoverable in the bounded review view.
    assert cli.main(["brief", "list", "--status", "review", "--json"]) == 0
    review = json.loads(capsys.readouterr().out)
    assert review["total"] == 31
    assert len(review["briefs"]) == 25
    assert cli.main(["brief", "list", "--for-oversee", "--json"]) == 0
    oversee_json = json.loads(capsys.readouterr().out)["briefs"]
    assert [row["title"] for row in oversee_json] == [
        "Approve rollout",
        "Retry storm",
        "Retry storm",
    ]
    assert len({row["id"] for row in oversee_json}) == 3

    # --include-heartbeats surfaces worker end-of-turn heartbeats.
    assert (
        cli.main(["brief", "list", "--include-heartbeats", "--limit", "0", "--json"])
        == 0
    )
    hb_titles = [row["title"] for row in json.loads(capsys.readouterr().out)["briefs"]]
    assert "Dispatched worker ended a turn (demo)" in hb_titles

    # --full preserves untruncated summary text; --all includes resolved + unfiltered history across divisions.
    assert cli.main(["brief", "list", "--for-oversee", "--limit", "2", "--full"]) == 0
    assert "Line one of details.\ndetailed context" in capsys.readouterr().out

    assert cli.main(["brief", "list", "--all", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["briefs"]) == 35


def test_decisions_list_filters_resolved_by_default_and_caps(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    long_body = "First line\n" + ("option explanation " * 14)
    rows: list[dict[str, object]] = [
        {
            "id": f"d-old-{idx:02d}",
            "division": "media",
            "kind": "unknown",
            "cleared": 1000.0 + idx,
            "seen": 900.0 + idx,
        }
        for idx in range(40)
    ]
    rows.append(
        {
            "id": "d-ans",
            "division": "media",
            "kind": "question",
            "title": "Answered choice",
            "answer": "Ship it",
            "seen": 1500.0,
        }
    )
    rows.extend(
        {
            "id": f"d-open-{idx:02d}",
            "division": "media" if idx % 2 == 0 else "ops",
            "kind": "question",
            "title": f"Open choice {idx:02d}",
            "summary": long_body,
            "seen": 2000.0 + idx,
        }
        for idx in range(3)
    )
    divisions.write_json_list(decision_records.path_for_decisions(), rows)

    assert cli.main(["decisions", "list"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("d-open-02 [media | question | open] Open choice 02 — ")
    assert lines[0].endswith("...")
    assert "Showing 3 of 3 open decisions (41 resolved omitted;" in lines[-1]

    monkeypatch.setenv("AGENT_OPS_DIVISION", "ops")
    assert cli.main(["decisions", "list", "--json"]) == 0
    ops_rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in ops_rows] == ["d-open-01"]

    monkeypatch.delenv("AGENT_OPS_DIVISION")
    assert cli.main(["decisions", "list", "--limit", "1", "--full"]) == 0
    full_out = capsys.readouterr().out
    assert "First line\noption explanation" in full_out
    assert "Showing 1 of 3 open decisions (2 older, 41 resolved omitted;" in full_out

    assert cli.main(["decisions", "list", "--all", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 44


def test_handoff_list_filters_retired_scopes_and_orders_newest_first(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise a generated ID collision within one minute, then unique draws.
    draws = iter([0, *range(33)])

    def generated(prefix: str, _moment: float) -> str:
        return f"{prefix}-19700101-0050-{next(draws):04x}"

    monkeypatch.setattr(divisions, "make_id", generated)
    long_msg = "Step one.\n" + ("follow-up action " * 14)
    for idx in range(30):
        _ = handoffs.add_handoff(
            handoffs.HandoffInput("media", f"Active {idx:02d}", long_msg),
            now=3000.0 + idx,
        )
    done_item = handoffs.add_handoff(
        handoffs.HandoffInput("media", "Completed", "Already done"), now=2900.0
    )
    _ = handoffs.mark_done(done_item.id, now=2950.0)
    acked_inbox = handoffs.add_handoff(
        handoffs.HandoffInput("media", "Acked notice", "Already seen", inbox=True),
        now=2960.0,
    )
    _ = handoffs.acknowledge(acked_inbox, now=2970.0)
    _ = handoffs.add_handoff(
        handoffs.HandoffInput("ops", "Ops task", "Other division"), now=3050.0
    )

    monkeypatch.setenv("AGENT_OPS_DIVISION", "media")
    assert cli.main(["handoff", "list"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 26
    assert "Active 29" in lines[0]
    assert "Ops task" not in "\n".join(lines)
    assert "Completed" not in "\n".join(lines)
    assert "Acked notice" not in "\n".join(lines)
    assert lines[0].endswith("...")
    assert "Showing 25 of 30 active handoffs (5 older, 2 retired omitted;" in lines[-1]

    assert cli.main(["handoff", "list", "--limit", "3", "--full"]) == 0
    full_out = capsys.readouterr().out
    assert "Step one.\nfollow-up action" in full_out
    assert "Showing 3 of 30 active handoffs (27 older, 2 retired omitted;" in full_out

    assert cli.main(["handoff", "list", "--all", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["handoffs"]) == 33

    assert cli.main(["handoff", "list", "--limit", "-1"]) == 2
    assert "--limit must be >= 0" in capsys.readouterr().err


def _seed_garden_upkeep_state(now: float) -> dict[str, str]:
    old_hb = briefs.add_brief(
        briefs.BriefInput(
            "alpha",
            "Dispatched worker ended a turn (repo)",
            "Worker d-old ended a turn without filing a manual brief. Completion is unconfirmed.",
            "info",
            run_id="d-old",
        ),
        now=now - 2 * _DAY,
    )
    fresh_hb = briefs.add_brief(
        briefs.BriefInput(
            "alpha",
            "Dispatched worker ended a turn (repo)",
            "Worker d-new ended a turn without filing a manual brief. Completion is unconfirmed.",
            "info",
            run_id="d-new",
        ),
        now=now - 3600.0,
    )
    aged_info = briefs.add_brief(
        briefs.BriefInput("alpha", "Aged info", "Old notice", "info"),
        now=now - 5 * _DAY,
    )
    fresh_info = briefs.add_brief(
        briefs.BriefInput("alpha", "Fresh info", "Recent notice", "info"),
        now=now - _DAY,
    )
    stale_blocker = briefs.add_brief(
        briefs.BriefInput("alpha", "Old blocker", "Still blocked", "blocker"),
        now=now - 4 * _DAY,
    )
    stale_decision = briefs.add_brief(
        briefs.BriefInput("alpha", "Old decision", "Needs choice", "decision"),
        now=now - 4 * _DAY,
    )
    resolved_brief = briefs.add_brief(
        briefs.BriefInput("alpha", "Resolved brief", "Closed", "info"),
        now=now - 100.0,
    )
    _ = briefs.resolve_brief(resolved_brief.id, now=now - 50.0)

    divisions.write_json_list(
        decision_records.path_for_decisions(),
        [
            {
                "id": "dec-cleared",
                "division": "alpha",
                "kind": "unknown",
                "cleared": now - 10.0,
            },
            {
                "id": "dec-local",
                "division": "alpha",
                "kind": "question",
                "local_disposition": "sprawl",
                "seen": now - 10.0,
            },
            {
                "id": "dec-done",
                "division": "alpha",
                "kind": "question",
                "answer": "yes",
                "acknowledged": now - 10.0,
                "seen": now - 20.0,
            },
            {
                "id": "dec-active",
                "division": "alpha",
                "kind": "question",
                "active": True,
                "seen": now - 10 * _DAY,
            },
            {
                "id": "dec-stale",
                "division": "alpha",
                "kind": "question",
                "title": "Pending choice",
                "seen": now - 5 * _DAY,
            },
        ],
    )

    done_h = handoffs.add_handoff(
        handoffs.HandoffInput("alpha", "Done work", "Finished"), now=now - _DAY
    )
    _ = handoffs.mark_done(done_h.id, now=now - 100.0)
    dep_done = handoffs.add_handoff(
        handoffs.HandoffInput("alpha", "Dep work", "Prerequisite"), now=now - 5 * _DAY
    )
    _ = handoffs.mark_done(dep_done.id, now=now - 4 * _DAY)
    dependent_open = handoffs.add_handoff(
        handoffs.HandoffInput(
            "alpha", "Follow-up", "Needs dep", after_handoff=dep_done.id
        ),
        now=now - 1000.0,
    )
    stale_h = handoffs.add_handoff(
        handoffs.HandoffInput("alpha", "Stale handoff", "Old task"), now=now - 5 * _DAY
    )
    standing_h = handoffs.add_handoff(
        handoffs.HandoffInput("alpha", "Standing build", "Keep going", run_length="8h"),
        now=now - 6 * _DAY,
    )
    handoffs.write_handoffs(
        handoffs.division_file("alpha"),
        [
            replace(h, delivered=now - 4 * _DAY) if h.id == stale_h.id else h
            for h in handoffs.read_handoffs(handoffs.division_file("alpha"))
        ],
    )
    return {
        "old_hb": old_hb.id,
        "fresh_hb": fresh_hb.id,
        "aged_info": aged_info.id,
        "fresh_info": fresh_info.id,
        "stale_blocker": stale_blocker.id,
        "stale_decision": stale_decision.id,
        "resolved_brief": resolved_brief.id,
        "done_h": done_h.id,
        "dep_done": dep_done.id,
        "dependent_open": dependent_open.id,
        "stale_h": stale_h.id,
        "standing_h": standing_h.id,
    }


def test_garden_deterministic_upkeep_dry_run_and_archive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = time.time()
    ids = _seed_garden_upkeep_state(now)

    def noop(_argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        return CommandResult(0, "", "")

    def run_pass(opts: garden.GardenOptions) -> garden.GardenDigest:
        return garden.run_garden(
            opts,
            now=now,
            events_path=tmp_path / "missing-events",
            nightly_dir=tmp_path / "missing-nightly",
            exec_fn=noop,
        )

    with patch.object(divisions, "file_lock", side_effect=PermissionError("read-only")):
        dry = run_pass(
            garden.GardenOptions(
                repos=(tmp_path,), dry_run=True, notify=True, prune=True
            )
        )
    assert (dry.notified, dry.report_path.exists()) == (False, False)
    assert dry.upkeep is not None
    assert (
        dry.upkeep.dry_run,
        dry.upkeep.briefs_archived,
        dry.upkeep.briefs_kept,
        dry.upkeep.briefs_flagged_stale,
    ) == (True, 3, 4, 2)
    assert (
        dry.upkeep.decisions_archived,
        dry.upkeep.decisions_kept,
        dry.upkeep.decisions_flagged_stale,
    ) == (3, 2, 1)
    assert (dry.upkeep.handoffs_archived, dry.upkeep.handoffs_kept) == (2, 3)
    assert not (divisions.state_path() / "archive").exists()

    no_prune = run_pass(garden.GardenOptions(repos=(tmp_path,)))
    assert (no_prune.upkeep, "## Upkeep" in no_prune.markdown) == (None, False)
    assert any("stale decision [alpha]" in f for f in no_prune.findings)
    assert not (divisions.state_path() / "archive").exists()

    live = run_pass(garden.GardenOptions(repos=(tmp_path,), prune=True))
    assert live.upkeep is not None
    assert (
        live.upkeep.briefs_archived,
        live.upkeep.briefs_kept,
        live.upkeep.briefs_flagged_stale,
    ) == (3, 4, 2)
    assert {b.id for b in briefs.list_briefs(include_resolved=True)} == {
        ids["fresh_hb"],
        ids["fresh_info"],
        ids["stale_blocker"],
        ids["stale_decision"],
    }
    archived_briefs = [
        json.loads(line)
        for line in (divisions.state_path() / "archive" / "briefs" / "alpha.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {
        row["id"] for row in archived_briefs if row.get("resolved") is not None
    } == {ids["resolved_brief"]}
    assert {row["id"] for row in archived_briefs} == {
        ids["old_hb"],
        ids["aged_info"],
        ids["resolved_brief"],
    }
    assert {row["id"] for row in decision_records.list_decisions()} == {
        "dec-active",
        "dec-stale",
    }
    assert {h.id for h in handoffs.list_handoffs(include_done=True)} == {
        ids["dep_done"],
        ids["dependent_open"],
        ids["standing_h"],
    }

    joined = "\n".join(live.findings)
    for needle in (
        f"stale brief [alpha | blocker] Old blocker ({ids['stale_blocker']}",
        f"stale brief [alpha | decision] Old decision ({ids['stale_decision']}",
        "stale decision [alpha] Pending choice (dec-stale",
    ):
        assert needle in joined
    md = live.markdown
    assert ("## Upkeep" in md, "Fresh info" not in md) == (True, True)
    assert "2 brief(s) need review" in md
    argv = ["garden", "--prune", "--dry-run", "--json", "--repos", str(tmp_path)]
    assert cli.main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["dry_run"], payload["upkeep"]["briefs_kept"]) == (True, 4)


def test_garden_digest_collapses_noise_and_stays_lean() -> None:
    noisy_briefs = [
        briefs.Brief(
            id=f"b-info-{idx}",
            division="alpha",
            title=f"Routine update {idx}",
            summary="Verbose log payload " * 40,
            severity="info",
            created=1000.0 + idx,
        )
        for idx in range(120)
    ]
    noisy_briefs.extend(
        briefs.Brief(
            id=f"b-blk-{idx}",
            division="alpha",
            title="Repeated blocker",
            summary="Same error detail " * 30,
            severity="blocker",
            created=2000.0 + idx,
        )
        for idx in range(5)
    )
    findings = ["demo: sprawl 1 fail, 0 warn"] * 12
    md = garden_report.render_markdown("2026-12-12", "24h", noisy_briefs, findings, {})
    assert len(md.encode("utf-8")) < 2048
    assert "120 brief(s) need review" in md
    assert "Routine update" not in md
    assert all(f"b-blk-{idx}" in md for idx in range(5))
    assert "demo: sprawl 1 fail, 0 warn (x12)" in md


def test_events_command_defaults_to_compact_actionable_window(
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = 1_700_000_000.0
    ev_path = paths.events_file()
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        json.dumps({"ts": now - 3 * _DAY, "kind": "hook-error", "msg": "too old"}),
        *[
            json.dumps({"ts": now - 600 + i, "kind": "state-reset", "n": i})
            for i in range(40)
        ],
        json.dumps({"ts": now - 300, "kind": "tick-spawn-failed", "unit": "u1"}),
        json.dumps({"ts": now - 100, "kind": "config-error", "detail": "bad toml"}),
    ]
    _ = ev_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    assert cli.main(["events"], now=now) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert "40 routine omitted" in lines[0]
    assert "config-error" in lines[1]
    assert "tick-spawn-failed" in lines[2]
    assert "too old" not in "\n".join(lines)
    assert "state-reset" not in "\n".join(lines)

    assert cli.main(["events", "--all", "--raw"], now=now) == 0
    raw_lines = capsys.readouterr().out.strip().splitlines()
    assert len(raw_lines) == 43


def test_handoff_carry_caps_large_notes_under_4kb_preserving_session_state(
    tmp_path: Path,
) -> None:
    note_file = tmp_path / "handoff-ovr-ap.md"
    huge_body = "\n".join(
        f"- Historical item {idx}: " + ("x" * 90) for idx in range(120)
    )
    session_section = "## Session-local state\n- monitor: watch build worker w1:p2\n"
    _ = note_file.write_text(f"{huge_body}\n\n{session_section}", encoding="utf-8")
    assert note_file.stat().st_size > 10_000

    carried = handoff_carry.prior_handoff_note(note_file)
    assert len(carried.encode("utf-8")) < 4096
    assert "truncated" in carried
    assert str(note_file) in carried
    assert "watch build worker w1:p2" in carried
    assert "Restart everything listed under Session-local state" in carried

    rendered = prompt_snapshot.render_oversee_prompt(
        "ovr-ap", "Base", division_name="alpha", state_dir=tmp_path
    )
    assert len(rendered.encode("utf-8")) < 4096


_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _dispatch_herdr(
    calls: list[list[str]], workspaces: list[dict[str, str]]
) -> dispatch_worker.Runner:
    launch = _fake_herdr(calls)

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args) == ["workspace", "list"]:
            return CommandResult(0, json.dumps({"result": {"workspaces": workspaces}}))
        return launch(args)

    return herdr


def test_dispatch_concise_tab_pane_labels_and_bounded_agent_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "agent-practice-ops"
    repo.mkdir()
    ap = {"agent-practice": divisions.Division("agent-practice", "ap", repos=(repo,))}
    monkeypatch.setattr(divisions, "load_divisions", lambda: ap)
    ws = [
        {"workspace_id": wid, "label": lbl}
        for wid, lbl in (
            ("w-ap", "ap:ao"),
            ("w-ov", "oversee"),
            ("w-ova", "oversee:ao"),
        )
    ]
    calls: list[list[str]] = []
    herdr, opts = _dispatch_herdr(calls, ws), dispatch_worker.DispatchOptions
    long_name = "fix-sprawl-grok-uninstall-name-long-slug"
    named = dispatch_worker.dispatch_worker(
        opts(str(repo), "Fix uninstall", "investigate", "claude", name=long_name),
        runner=herdr,
    )
    assert not named.error
    start = next(c for c in calls if c[:2] == ["agent", "start"])
    assert (start[2], len(start[2]) <= 32) == (named.agent, True)
    assert _AGENT_NAME_RE.fullmatch(start[2])
    tab = next(c for c in calls if c[:2] == ["tab", "create"])
    assert tab[tab.index("--label") + 1] == "ap:ao-fix-sprawl-grok-uninstal"
    assert ["pane", "rename", named.pane, "ap:ao-fix-sprawl-grok-uninstal"] in calls

    calls.clear()
    derived = dispatch_worker.dispatch_worker(
        opts(
            str(repo),
            "Audit slow startup latency.\nMore.",
            "review",
            "claude",
            oversee_scope="cross-division",
        ),
        runner=herdr,
        environ={"AGENT_RUNS_MODE": "route", "HERDR_WORKSPACE_ID": "w-ov"},
    )
    assert not derived.error
    second_tab = next(c for c in calls if c[:2] == ["tab", "create"])
    want_ov = "oversee:ao-review-agent-practice-op"
    assert second_tab[second_tab.index("--label") + 1] == want_ov
    assert ["pane", "rename", derived.pane, want_ov] in calls

    fresh_calls: list[list[str]] = []
    fresh = dispatch_worker.dispatch_worker(
        opts(str(repo), "Fix uninstall", "investigate", "claude", name=long_name),
        runner=_dispatch_herdr(fresh_calls, []),
    )
    assert not fresh.error
    assert ["tab", "rename", "w1:t1", "ap:ao"] in fresh_calls
    assert ["pane", "rename", fresh.pane, "ap:ao"] in fresh_calls

    cases = [
        ("books:ao", "", "books:ao"),
        ("books:ao", "workshop-epubcheck", "books:ao-workshop-epubcheck"),
        ("oversee:ao", "audit_ci", "oversee:ao-audit_ci"),
        ("ap:ao", "---", "ap:ao"),
    ]
    for ws_lbl, suffix, expected in cases:
        assert divisions.workspace_tab_label(ws_lbl, suffix) == expected
    for edge in ("123-UPPER!&-" + "x" * 30, "a-b-c-d-e-f-g-h-i-j-k-l-m-n", "---"):
        agent = dispatch_worker.worker_name(repo.name, "build", edge)
        assert (len(agent) <= 32, bool(_AGENT_NAME_RE.fullmatch(agent))) == (True, True)


def test_ten_char_division_workspace_labels_across_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "data-engine"
    repo.mkdir()
    configured = divisions.parse_divisions(
        {
            "agent-practice": {"short": "practice"},
            "data-engine": {"short": "data-eng", "repos": [str(repo)]},
            "ebooks": {"short": "seb", "workspace_prefix": "std-ebooks"},
            "image-services": {"short": "image-gen"},
            "demo-child": {"short": "demo-kid"},
        }
    )
    prefixes = [
        ("agent-practice", "practice"),
        ("data-engine", "data-eng"),
        ("ebooks", "std-ebooks"),
        ("image-services", "image-gen"),
        ("demo-child", "demo-kid"),
    ]
    for name, pfx in prefixes:
        div, ovr_lbl, ao_lbl = configured[name], f"{pfx}:ovr", f"{pfx}:ao"
        assert (
            divisions.workspace_label(div),
            divisions.worker_workspace_label(div),
            divisions.find_division(pfx, configured),
        ) == (ovr_lbl, ao_lbl, div)
        assert _AGENT_NAME_RE.fullmatch(divisions.agent_name(div))
        target = oversee_target.division_target(div, configured)
        assert (
            target.workspace_label,
            ovr_lbl in target.brief,
            ao_lbl in target.brief,
        ) == (ovr_lbl, True, True)
        leader = rotate_policy.find_leader(
            configured, [], {ovr_lbl: ("w", "idle")}, div.tag, target.session_label
        )
        assert leader is not None
        assert leader.ws_label == ovr_lbl
        for lbl, detached in ((ovr_lbl, True), (ao_lbl, False)):
            monkeypatch.setattr(
                standing_desk, "_lookup_workspace_label", lambda _w, v=lbl: v
            )
            env = {
                "HERDR_ENV": "1",
                "HERDR_WORKSPACE_ID": "w1",
                "AGENT_RUNS_RUN_ID": "r-1",
            }
            with standing_desk.detached_bindings(env):
                assert ("AGENT_RUNS_RUN_ID" not in env) is detached

    rows = [
        layout.WorkspaceRow(f"w{i}", lbl)
        for i, (_, pfx) in enumerate(reversed(prefixes))
        for lbl in (f"{pfx}:ao", f"{pfx}:ovr")
    ]
    assert [r.label for r in layout.compute_order(rows, configured)] == [
        lbl for _, pfx in prefixes for lbl in (f"{pfx}:ovr", f"{pfx}:ao")
    ]

    monkeypatch.setattr(divisions, "load_divisions", lambda: configured)
    calls: list[list[str]] = []
    res = dispatch_worker.dispatch_worker(
        dispatch_worker.DispatchOptions(
            str(repo), "Fix docs", "investigate", "claude", name="fix-docs-win-ci"
        ),
        runner=_dispatch_herdr(calls, []),
    )
    assert not res.error
    ws_create = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert ws_create[ws_create.index("--label") + 1] == "data-eng:ao"
    assert ["tab", "rename", "w1:t1", "data-eng:ao"] in calls
    assert ["pane", "rename", res.pane, "data-eng:ao"] in calls


def test_pruning_preserves_action_and_linked_info(tmp_path: Path) -> None:

    rows = [
        briefs.Brief(
            "b-active", "alpha", "Act", "Investigate", "info", 1, work="action"
        ),
        briefs.Brief(
            "b-linked", "alpha", "Link", "Waiting", "info", 1, handoff_id="h-active"
        ),
    ]
    ledger = tmp_path / "briefs" / "alpha.json"
    divisions.write_json_list(ledger, [item.to_dict() for item in rows])
    queue = tmp_path / "handoffs" / "alpha.json"
    divisions.write_json_list(
        queue,
        [
            {
                "id": "h-active",
                "division": "alpha",
                "created": 1,
                "title": "Act",
                "message": "Waiting",
            }
        ],
    )
    before = ledger.read_bytes()
    result = garden_prune.run_upkeep(tmp_path, now=10 * _DAY)
    assert result.briefs_archived == 0
    assert (result.handoffs_archived, result.handoffs_kept) == (0, 1)
    assert ledger.read_bytes() == before


@pytest.mark.parametrize(
    "unsafe", ["decision", "run", "boolean", "malformed", "incomplete"]
)
def test_upkeep_preserves_unsafe_neighbors(tmp_path: Path, unsafe: str) -> None:
    active = briefs.Brief(
        "b-live", "alpha", "Act", "Review", "info", 1, run_id="r", work="history"
    )
    done = replace(active, id="b-done", run_id="", resolved=2)
    ledger = tmp_path / "briefs" / "alpha.json"
    ledger.parent.mkdir()
    rows: list[object] = [active.to_dict(), done.to_dict()]
    if unsafe == "decision":
        divisions.write_json_list(
            tmp_path / "decisions.json", [{"id": "b-live", "active": True}]
        )
    elif unsafe == "run":
        divisions.write_json_list(tmp_path / "merge-holds.json", [{"key": "r"}])
    elif unsafe == "incomplete":
        divisions.write_json_list(tmp_path / "merge-holds.json", [{}])
    elif unsafe == "boolean":
        rows[0] = {**active.to_dict(), "work": "action", "resolved": False}
    else:
        rows.append(1)
    _ = ledger.write_text(json.dumps(rows), encoding="utf-8")
    _ = garden_prune.run_upkeep(tmp_path, now=10 * _DAY)
    remaining = json.loads(ledger.read_text(encoding="utf-8"))
    assert remaining == (
        rows if unsafe in {"malformed", "incomplete", "boolean"} else rows[:1]
    )


def test_retention_scopes_links_and_reports_held_blockers(tmp_path: Path) -> None:
    rows = [
        briefs.Brief("b-held", "alpha", "Blocked", "Check", "blocker", 1),
        briefs.Brief("b-open", "alpha", "Link", "Pending", "info", 1, handoff_id="h"),
        briefs.Brief(
            "b-done", "alpha", "Link", "Done", "info", 1, handoff_id="finished"
        ),
    ]
    divisions.write_json_list(
        tmp_path / "briefs/alpha.json", [r.to_dict() for r in rows]
    )
    divisions.write_json_list(tmp_path / "merge-holds.json", [{"key": "b-held"}])
    item = {
        "id": "h",
        "division": "alpha",
        "created": 1,
        "done": None,
        "title": "Act",
        "message": "Check",
    }
    divisions.write_json_list(
        tmp_path / "handoffs/alpha.json", [item, dict(item, id="finished", done=2)]
    )
    divisions.write_json_list(
        tmp_path / "handoffs/beta.json", [dict(item, division="beta")]
    )
    result = garden_prune.run_upkeep(tmp_path, now=10 * _DAY)
    assert (result.handoffs_archived, result.handoffs_kept) == (2, 1)
    assert result.briefs_flagged_stale == 1
    assert [
        r["id"] for r in divisions.read_json_list(tmp_path / "handoffs/alpha.json")
    ] == ["h"]


def test_bad_brief_stamp_preserves_linked_queue(tmp_path: Path) -> None:
    brief = briefs.Brief("b", "alpha", "Link", "Pending", "info", 1, handoff_id="h")
    divisions.write_json_list(
        tmp_path / "briefs/alpha.json", [dict(brief.to_dict(), resolved=False)]
    )
    queue = tmp_path / "handoffs/alpha.json"
    divisions.write_json_list(
        queue,
        [
            {
                "id": "h",
                "division": "alpha",
                "title": "Act",
                "message": "Check",
                "created": 1,
            }
        ],
    )
    before = queue.read_bytes()
    result = garden_prune.run_upkeep(tmp_path, now=10 * _DAY)
    assert queue.read_bytes() == before
    assert result.stale_findings


def test_retention_protects_unreleased_hold_sources(tmp_path: Path) -> None:
    brief = briefs.Brief("b-source", "alpha", "Note", "Context", "info", 1)
    ledger = tmp_path / "briefs/alpha.json"
    divisions.write_json_list(
        ledger, [brief.to_dict(), replace(brief, id="b-old").to_dict()]
    )
    divisions.write_json_list(
        tmp_path / "merge-holds.json",
        [
            {"key": "d-open", "source": "b-source"},
            {"key": "d-released", "source": "b-old", "released": 3},
        ],
    )
    result = garden_prune.run_upkeep(tmp_path, now=10 * _DAY)
    assert (result.briefs_archived, result.briefs_kept) == (1, 1)
    assert divisions.read_json_list(ledger) == [brief.to_dict()]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("done", False),
        ("delivered", False),
        ("created", True),
        ("reminded", "invalid"),
        ("delivered", float("inf")),
        ("done", float("nan")),
    ],
)
@pytest.mark.parametrize("folder", ["handoffs", "handoffs/inbox"])
def test_invalid_handoff_stamp_prevents_pruning(
    tmp_path: Path, field: str, value: object, folder: str
) -> None:
    row = {
        "id": "h",
        "title": "Check",
        "message": "Review",
        "division": "alpha",
        "created": 1,
    }
    queue = tmp_path / folder / "alpha.json"
    divisions.write_json_list(
        queue, [{**row, field: value}, dict(row, id="done", done=2)]
    )
    before = queue.read_bytes()
    result = garden_prune.run_upkeep(tmp_path, now=10 * _DAY)
    assert queue.read_bytes() == before
    assert result.dry_run
    assert result.stale_findings


def test_upkeep_reports_consolidation(tmp_path: Path) -> None:
    path = tmp_path / "briefs" / "alpha.json"
    brief = brief_records.Brief("b-first", "alpha", "Same notice", "x", "info", 1)
    divisions.write_json_list(
        path, [brief.to_dict(), replace(brief, id="b-copy", created=2).to_dict()]
    )
    before = path.read_bytes()

    summary = garden_prune.run_upkeep(
        tmp_path, now=10_000.0, policy=garden_prune.PrunePolicy(dry_run=True)
    )

    assert summary.consolidation is not None
    assert summary.consolidation[0] == "exact: 1 group(s)"
    assert "b-copy" in "\n".join(summary.consolidation)
    assert path.read_bytes() == before


def test_upkeep_reports_each_unreadable_brief_archive(tmp_path: Path) -> None:
    folder = tmp_path / "archive" / "briefs"
    folder.mkdir(parents=True)
    _ = (folder / "alpha.jsonl").write_text("{\n", encoding="utf-8")
    _ = (folder / "beta.jsonl").write_text("", encoding="utf-8")

    summary = garden_prune.run_upkeep(tmp_path, now=1.0)

    ((division, line),) = summary.stale_by_division
    assert division == "alpha"
    assert "alpha.jsonl" in line
    assert summary.stale_findings == (line,)
    limited = garden_prune.run_upkeep(
        tmp_path, now=1.0, allowed_divisions=frozenset({"beta"})
    )
    assert limited.stale_by_division == ()


def test_upkeep_keeps_unreadable_archives_when_retention_fails(tmp_path: Path) -> None:
    folder = tmp_path / "archive" / "briefs"
    folder.mkdir(parents=True)
    _ = (folder / "alpha.jsonl").write_text("{\n", encoding="utf-8")

    with patch.object(
        brief_records.Retention, "load", side_effect=ValueError("bad store")
    ):
        summary = garden_prune.run_upkeep(tmp_path, now=1.0)

    ((division, line),) = summary.stale_by_division
    assert division == "alpha"
    assert summary.stale_findings == ("bad store", line)
