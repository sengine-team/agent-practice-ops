"""Tests for the read-only ``agent-ops garden`` digest and Herdr pointer wake alert."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import adhoc, garden
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def test_run_garden_aggregates_events_repos_nightly_and_notifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    events = tmp_path / "events.jsonl"
    events.write_text(
        json.dumps({"ts": 4950.0, "kind": "tick-spawn-failed"})
        + "\n"
        + json.dumps({"ts": 4960.0, "kind": "tick-spawn-failed"})
        + "\n"
        + json.dumps({"ts": 10.0, "kind": "hook-error"})
        + "\n",
        encoding="utf-8",
    )
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    (repo / "agent-practice-sprawl.toml").write_text("", encoding="utf-8")
    (repo / "agent-practice-docs.toml").write_text("", encoding="utf-8")
    nightly = tmp_path / "nightly"
    nightly.mkdir()
    (nightly / "2026-12-08.md").write_text(
        "VERDICT: CHECK - fix handle leak\n", encoding="utf-8"
    )

    hdir = tmp_path / "state" / "agent-ops" / "handoffs"
    hdir.mkdir(parents=True)
    (hdir / "pdomain.json").write_text(
        json.dumps(
            [
                {
                    "id": "h-old",
                    "division": "pdomain",
                    "title": "Mirror lag",
                    "message": "Check B2",
                    "created": 1000.0,
                    "delivered": None,
                    "done": None,
                }
            ]
        ),
        encoding="utf-8",
    )

    sent: list[list[str]] = []
    agents = [
        {"name": "oversee", "agent_status": "idle", "pane_id": "w0:p1"},
        {"name": "ovr-pd", "agent_status": "blocked", "pane_id": "w2:p1"},
        {"name": "ar-1234-u1", "agent_status": "blocked", "pane_id": "w1:p2"},
    ]
    replies: dict[str, CommandResult] = {
        "agent-practice-sprawl": CommandResult(1, "2 fail, 3 warn (enforce)", ""),
        "agent-practice-docs": CommandResult(1, "", "broken link"),
        "herdr": CommandResult(0, json.dumps({"result": {"agents": agents}}), ""),
        "systemctl": CommandResult(
            0, "broken.service loaded failed failed Broken\n", ""
        ),
    }

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        cmd = list(argv)
        if cmd[:3] == ["herdr", "agent", "prompt"]:
            sent.append(cmd)
            return CommandResult(0, "ok", "")
        if cmd[:3] == ["herdr", "agent", "read"]:
            prompt = "Reason: rsync\nRequesting permission for:\n   tools/upgrade/ship v3.4.2\n"
            return CommandResult(0, prompt, "")
        return replies.get(cmd[0], CommandResult(0, "", ""))

    (repo / ".git").mkdir()
    _ = adhoc.record_pre_tool(
        str(repo), "tools/upgrade/ship v3.4.2", host="agy", session_id="s1", now=4975.0
    )
    res = garden.run_garden(
        garden.GardenOptions(since="1h", repos=(repo,), notify=True, wake=True),
        now=5000.0,
        events_path=events,
        nightly_dir=nightly,
        exec_fn=fake_exec,
    )
    assert res.notified is True
    assert res.report_path.is_file()
    assert any("tick-spawn-failed x2" in f for f in res.findings)
    assert not any("hook-error" in f for f in res.findings)
    assert any("demo-repo: sprawl 2 fail" in f for f in res.findings)
    assert any("demo-repo: agent-practice-docs" in f for f in res.findings)
    assert any("VERDICT: CHECK" in f for f in res.findings)
    assert any(
        "blocked agent ar-1234-u1" in f and "tools/upgrade/ship v3.4.2" in f
        for f in res.findings
    )
    assert any("herdr: blocked leader ovr-pd" in f for f in res.findings)
    assert any("handoff: stuck >30m [pdomain] h-old" in f for f in res.findings)
    assert any("adhoc (demo-repo): repo-script x1" in f for f in res.findings)
    assert any("failed user unit broken.service (repo:" in f for f in res.findings)
    assert len(sent) == 1
    assert sent[0][:4] == ["herdr", "agent", "prompt", "oversee"]
    assert "wake-oversee.md" in sent[0][4]


def test_run_garden_clean_skips_notification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    calls: list[list[str]] = []

    def fake_exec(argv: Sequence[str], _cwd: Path | None) -> CommandResult:
        calls.append(list(argv))
        if argv[0] == "systemctl":
            return CommandResult(0, "", "")
        return CommandResult(0, "0 fail, 0 warn", "")

    res = garden.run_garden(
        garden.GardenOptions(since="24h", repos=(tmp_path,), notify=True),
        now=1000.0,
        events_path=tmp_path / "missing.jsonl",
        nightly_dir=tmp_path / "missing-nightly",
        exec_fn=fake_exec,
    )
    assert res.findings == ()
    assert res.notified is False
    assert "No actionable findings." in res.markdown
    assert not any(c[:3] == ["herdr", "agent", "prompt"] for c in calls)
