"""Tests for deterministic all-division status report generation and oversee wiring."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from agent_ops import division_status, divisions, prompt_snapshot
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _sample_divs(tmp_path: Path) -> dict[str, divisions.Division]:
    return divisions.parse_divisions(
        {
            "books": {"short": "books", "cwd": str(tmp_path)},
            "scans": {
                "short": "pd",
                "parent": "books",
                "repos": [str(tmp_path / "scans-data")],
            },
            "agent-practice": {
                "short": "ap",
                "repos": [str(tmp_path / "agent-practice-ops")],
            },
        }
    )


def _fake_herdr(
    agents: list[dict[str, str]],
    workspaces: list[dict[str, str]],
    *,
    fail: bool = False,
):
    def run(args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("agent", "list"):
            if fail:
                return CommandResult(0, '{"result":{"agents":[null]}}')
            return CommandResult(0, json.dumps({"result": {"agents": agents}}), "")
        if head == ("workspace", "list"):
            return CommandResult(
                0, json.dumps({"result": {"workspaces": workspaces}}), ""
            )
        return CommandResult(0, "{}", "")

    return run


def test_ensure_status_report_covers_state_runs_briefs_handoffs_and_garden(
    tmp_path: Path,
) -> None:
    now = 1_800_000_000.0
    state = tmp_path / "state"
    divs = _sample_divs(tmp_path)
    (tmp_path / "agent-practice-ops").mkdir()
    (tmp_path / "scans-data").mkdir()

    run_dir = state / "runs" / "r-1"
    run_dir.mkdir(parents=True)
    _ = (run_dir / "run.json").write_text(
        json.dumps(
            {
                "id": "r-1",
                "title": "Fix handoffs",
                "status": "running",
                "started": now - 600,
                "repos": [str(tmp_path / "agent-practice-ops")],
            }
        ),
        encoding="utf-8",
    )
    (state / "briefs").mkdir(parents=True)
    _ = (state / "briefs" / "agent-practice.json").write_text(
        json.dumps(
            [
                {
                    "id": "b-1",
                    "division": "agent-practice",
                    "severity": "blocker",
                    "title": "Handoff bug",
                    "created": now - 60,
                    "summary": "fix it",
                    "resolved": None,
                }
            ]
        ),
        encoding="utf-8",
    )
    (state / "handoffs").mkdir(parents=True)
    _ = (state / "handoffs" / "agent-practice.json").write_text(
        json.dumps(
            [
                {
                    "id": "h-1",
                    "division": "agent-practice",
                    "title": "Status report",
                    "message": "build it",
                    "created": now - 300,
                    "delivered": None,
                    "done": None,
                }
            ]
        ),
        encoding="utf-8",
    )
    (state / "garden" / "divisions").mkdir(parents=True)
    latest = state / "garden" / "latest.md"
    _ = latest.write_text(
        "# Digest\n\n- systemd: failed user unit demo.service\n", encoding="utf-8"
    )
    os.utime(latest, (now - 1200, now - 1200))
    ap_g = state / "garden" / "divisions" / "agent-practice.md"
    _ = ap_g.write_text(
        "# AP\n\n- agent-practice-ops: sprawl 1 fail\n", encoding="utf-8"
    )
    os.utime(ap_g, (now - 1200, now - 1200))
    pd_g = state / "garden" / "divisions" / "scans.md"
    _ = pd_g.write_text("# PD\n\nNo actionable findings.\n", encoding="utf-8")
    os.utime(pd_g, (now - 100_000, now - 100_000))

    runner = _fake_herdr(
        agents=[
            {
                "name": "ovr-ap",
                "workspace_id": "wAP",
                "pane_id": "wAP:p1",
                "agent_status": "idle",
            }
        ],
        workspaces=[
            {"label": "ap:ovr", "workspace_id": "wAP"},
            {"label": "pd:ovr", "workspace_id": "wPD"},
            {"label": "ovr:books", "workspace_id": "wBK"},
        ],
    )
    res = division_status.ensure_status_report(
        division_status.StatusOptions(now=now, state_dir=state),
        runner=runner,
        configured=divs,
    )
    assert res.generated is True
    assert res.reason == "missing"
    assert res.path == state / "status" / "all-divisions.md"
    assert res.path.is_file()
    assert "live (idle, wAP/wAP:p1)" in res.markdown
    assert "sleeping (wPD)" in res.markdown
    assert "sleeping (wBK)" in res.markdown
    assert "Fix handoffs [running; no active worker, r-1]" in res.markdown
    assert "Active runs:" not in res.markdown
    assert "[blocker] Handoff bug" in res.markdown
    assert "1 review briefs. Limit off." in res.markdown
    assert res.report is not None
    pending = {d.name: d.pending_review.total for d in res.report.divisions}
    assert pending == {"agent-practice": 1, "books": 0, "scans": 0}
    assert "h-1 [queued] Status report" in res.markdown
    assert "systemd: failed user unit demo.service" in res.markdown
    assert "scans garden digest: stale" in res.markdown
    assert "books garden digest: missing" in res.markdown

    # Fresh reuse when called again within max_age_s
    os.utime(res.path, (now, now))
    reused = division_status.ensure_status_report(
        division_status.StatusOptions(now=now + 60, state_dir=state),
        runner=runner,
        configured=divs,
    )
    assert reused.generated is False
    assert reused.reason == "fresh"

    # Regenerates automatically when stale
    stale_time = now - 7200
    os.utime(res.path, (stale_time, stale_time))
    regenerated = division_status.ensure_status_report(
        division_status.StatusOptions(now=now, state_dir=state),
        runner=_fake_herdr([], [], fail=True),
        configured=divs,
    )
    assert regenerated.generated is True
    assert regenerated.reason == "stale"
    assert "worker inventory unavailable" in regenerated.markdown
    assert "herdr: unavailable" in regenerated.markdown


def test_oversee_startup_snapshot_generates_all_division_report_when_missing(
    tmp_path: Path, monkeypatch: object
) -> None:
    cfg = tmp_path / "config" / "agent-ops"
    cfg.mkdir(parents=True)
    _ = (cfg / "config.toml").write_text(
        '[divisions.agent-practice]\nshort = "ap"\n', encoding="utf-8"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # type: ignore[attr-defined]
    state = tmp_path / "state"
    rendered = prompt_snapshot.render_oversee_prompt(
        "oversee",
        "General brief",
        division_name="",
        state_dir=state,
        runner=_fake_herdr([], [], fail=True),
    )
    report_file = state / "status" / "all-divisions.md"
    assert report_file.is_file()
    assert f"All-division status report: {report_file}" in rendered
    assert "herdr: unavailable" in report_file.read_text(encoding="utf-8")


def test_build_stall_only_in_owning_division(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import build_monitor

    repo = tmp_path / "agent-practice-ops"
    repo.mkdir()
    divs = _sample_divs(tmp_path)
    monkeypatch.setattr(
        build_monitor,
        "stalls",
        lambda *_: [(repo, "stall:d-example"), (repo, "stall:d-second")],
    )
    args = division_status.StatusOptions(state_dir=tmp_path / "state")
    run = _fake_herdr([], [])
    result = division_status.ensure_status_report(args, runner=run, configured=divs)
    assert result.report is not None
    assert [d.name for d in result.report.divisions if d.build_stall] == [
        "agent-practice"
    ]
    assert result.markdown.count("stall:d-example") == 1
    assert result.markdown.count("stall:d-second") == 1
    monkeypatch.setattr(build_monitor, "stalls", lambda *_: [])
    assert (
        "stall:d-example"
        not in division_status.ensure_status_report(
            args, runner=run, configured=divs
        ).markdown
    )
