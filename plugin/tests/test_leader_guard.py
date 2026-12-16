"""Unit tests for leader_guard: idle clocks, held work, and rotation engine policy."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cli,
    desk_rearm,
    divisions,
    leader_load,
    oversee,
    oversee_herdr,
    oversee_sessions,
    prompts,
    quota_select,
    rotate,
)
from agent_ops.commands import CommandResult
from agent_ops.jsontypes import JsonObject
from agent_ops.rotate_engine import DIVISION_SWITCH_MARGIN, clear_lead
from test_rotation_guard import _divs, _RotationHerdr

if TYPE_CHECKING:
    from pathlib import Path

HOUR = 3600.0


def test_working_leader_resets_idle_clock() -> None:
    now = time.time()
    _ = oversee_sessions.idle_seconds("ap:ovr", "idle:5", resting=True, now=now - HOUR)
    idle = oversee_sessions.idle_seconds
    assert idle("ap:ovr", "idle:5", resting=True, now=now) == HOUR
    assert idle("ap:ovr", "working:6", resting=False, now=now) == 0.0
    assert idle("ap:ovr", "idle:7", resting=True, now=now + 5) == 0.0


def test_leader_load_requires_live_workers(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    divs = divisions.parse_divisions(
        {"agent-practice": {"short": "ap", "repos": [str(repo)]}}
    )
    div = divs["agent-practice"]
    rows = [
        {"name": "d-1", "workspace_id": "wA1", "agent_status": "working"},
        {"name": "d-2", "workspace_id": "wA1", "agent_status": "done"},
        {"name": "x", "workspace_id": "wZZ", "agent_status": "working"},
    ]
    agents = [JsonObject(r) for r in rows]
    ws_ids = {"ap:ao": "wA1"}
    load = leader_load.collect_load(div, divs, agents, ws_ids)
    assert (load.dispatches, load.busy) == (("d-1",), True)
    assert load.describe() == "1 running dispatch(es)"
    run_id = "r-20261215-0101-123a"
    run_dir = prompts.state_root() / "runs" / run_id
    run_dir.mkdir(parents=True)
    record = {"id": run_id, "status": "running", "units_repo": str(repo)}
    _ = (run_dir / "run.json").write_text(json.dumps(record), "utf-8")
    load = leader_load.collect_load(div, divs, [], ws_ids)
    assert not load.busy
    runner = JsonObject(
        pane_id="wR:p1",
        agent_status="working",
        cwd=str(repo / ".worktrees" / f"run-{run_id}-unit"),
    )
    load = leader_load.collect_load(div, divs, [runner], ws_ids)
    assert len(load.runs) == 1
    assert leader_load.collect_load(None, divs, agents, ws_ids).busy is False


@pytest.mark.parametrize(
    ("scores", "want"),
    [
        ({"codex": 0.95, "claude": 0.80}, True),
        ({"codex": 0.94, "claude": 0.80}, False),
        ({"codex": 0.5, "claude": None}, True),
        ({"codex": 0.9}, False),
        ({"claude": 0.1}, False),
    ],
)
def test_clear_lead_needs_a_switch_margin_or_a_skipped_engine(
    scores: dict[str, float | None], *, want: bool
) -> None:
    rows = [
        {"agent": k, "value": v, "skipped": None if v else "no quota"}
        for k, v in scores.items()
    ]
    reply = json.dumps({"scores": rows})
    assert clear_lead(reply, "codex", "claude", DIVISION_SWITCH_MARGIN) is want


def test_rotation_requested_and_division_paused() -> None:
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=100.0)
    assert not oversee_sessions.rotation_requested("ap:ovr", "wH2:p7")
    oversee_sessions.record_rotation_request("ap:ovr", "wH2:p7", "codex", deferred=True)
    assert oversee_sessions.rotation_requested("ap:ovr", "wH2:p7")
    assert not oversee_sessions.rotation_requested("ap:ovr", "wH2:p8")
    oversee_sessions.record_rotation_request(
        "ap:ovr", "wH2:p7", "", deferred=True, model="gemini-4-neon-low"
    )
    assert oversee_sessions.rotation_requested("ap:ovr", "wH2:p7")
    assert oversee_sessions.requested_rotation("ap:ovr", "wH2:p7") == (
        "",
        "gemini-4-neon-low",
    )
    assert oversee_sessions.requested_rotation("ap:ovr", "") == ("", "")
    assert oversee_sessions.requested_rotation_model("ap:ovr", "wH2:p8") == ""
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=200.0)
    assert not oversee_sessions.rotation_requested("ap:ovr", "wH2:p7")
    assert oversee_sessions.requested_rotation_model("ap:ovr", "wH2:p7") == ""
    oversee_sessions.mark_nudged("ap:ovr", now=210.0)
    assert oversee_sessions.rotation_requested("ap:ovr", "wH2:p7")
    assert not leader_load.division_paused("agent-practice")
    paused = divisions.state_path() / "paused-divisions.json"
    divisions.write_json_list(paused, [{"division": "agent-practice", "since": 1.0}])
    assert leader_load.division_paused("agent-practice")
    assert not leader_load.division_paused("sys")


@pytest.mark.parametrize("mode", ["now", "early", "model-only"])
def test_oversee_named_model_rotation_and_override(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    divs = divisions.parse_divisions({"agent-practice": {"short": "ap"}})
    oversee_sessions.record_session_start("ap:ovr", "wH2:p7", now=time.time() - HOUR)
    herdr, ovr = _RotationHerdr("> "), ("agy", ("--model", "gemini-4-neon-high"))
    monkeypatch.setattr(divisions, "load_divisions", lambda: divs)
    monkeypatch.setattr(oversee, "make_runner", lambda _c: herdr)
    for mod in (oversee_herdr, quota_select):
        monkeypatch.setattr(mod, "active_override", lambda _r: ovr)
    base = ["oversee", "ap", "--rotate", "--handoff-pane", "wH2:p7"]
    req = [
        *base,
        *([] if mode == "model-only" else ["--kind", "agy"]),
        "--model",
        "gemini-4-neon-low",
    ]
    if mode != "now":
        assert cli.main(req) == 1
        assert "gemini-4-neon-low" in capsys.readouterr().err
        want_kind = "" if mode == "model-only" else "agy"
        assert oversee_sessions.requested_rotation("ap:ovr", "wH2:p7") == (
            want_kind,
            "gemini-4-neon-low",
        )
    hp = prompts.handoff_path("ovr-ap")
    hp.parent.mkdir(parents=True, exist_ok=True)
    _ = hp.write_text("Open work: h-1\n", encoding="utf-8")
    assert cli.main(req if mode == "now" else base) == 0
    assert "rotated ap:ovr -> agy (wH2:p2)" in capsys.readouterr().out
    start = next(c for c in herdr.calls if c[:2] == ["agent", "start"])
    got = (start[start.index("--kind") + 1], start[start.index("--model") + 1])
    assert got == ("agy", "gemini-4-neon-low")
    assert (
        start.count("--model"),
        "gemini-4-neon-high" in start,
        "gemini-4-hydrogen-medium" in start,
    ) == (1, False, False)
    assert oversee_sessions.requested_rotation("ap:ovr", "wH2:p7") == ("", "")
    f_herdr, s_herdr = _RotationHerdr("> "), _RotationHerdr("> ")
    s_herdr.agents.clear()
    oversee_sessions.record_rotation_request(
        "ap:ovr", "wH2:p7", "", deferred=True, model="gemini-4-neon-low"
    )
    _ = hp.write_text("Open work: h-2\n", encoding="utf-8")
    monkeypatch.setattr(oversee, "make_runner", lambda _c: f_herdr)
    assert cli.main(["oversee", "ap", "--rotate", "--force", "--kind", "claude"]) == 0
    f_start = next(c for c in f_herdr.calls if c[:2] == ["agent", "start"])
    assert (f_start[f_start.index("--kind") + 1], "--model" in f_start) == (
        "claude",
        False,
    )
    opts = oversee.OverseeOptions(division="ap", model=" gemini-4-neon-low ")
    res = oversee.ensure_oversee(opts, runner=s_herdr, configured=divs)
    s_start = next(c for c in s_herdr.calls if c[:2] == ["agent", "start"])
    assert res.action == "restarted"
    assert s_start[s_start.index("--model") + 1] == "gemini-4-neon-low"


def test_rotation_recovers_only_a_confirmed_leaderless_workspace() -> None:
    spec = rotate.Rotation(
        lambda *_: ("claude", "p"), force=True, leaderless=desk_rearm.leaderless_status
    )

    def once(mark: str, other: str = "") -> list[str]:
        pane = {"workspace_id": "w", "pane_id": "p", "tab_id": "t", "label": mark}
        panes = [pane, dict(pane, pane_id="p2", label=other)] if other else [pane]
        ws = {"workspace_id": "w", "label": "ap:ovr"}
        hit = {"panes": panes, "tabs": panes, "agents": [], "workspaces": [ws]}
        reply = CommandResult(0, json.dumps({"result": hit}))
        return rotate.run_rotation(lambda _: reply, _divs(), "ap", spec)

    assert once("ap:ovr") == ["rotated ap:ovr -> claude (p)"]
    assert once("ap:ovr-sleeping") == ["skipped ap:ovr (sleeping)"]
    assert once("ap:ovr-sleeping", "ap:ovr") == ["rotated ap:ovr -> claude (p)"]
