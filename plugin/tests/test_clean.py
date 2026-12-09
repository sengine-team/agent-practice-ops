"""Unit tests for ``agent-ops clean`` worker pane cleanup and session pruning."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    clean,
    clean_cli,
    clean_idle,
    dispatch_worktree_store,
    interactive_store,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@dataclass
class _FakeHerdr:
    workspaces: list[dict[str, object]]
    panes: list[dict[str, object]]
    tabs: list[dict[str, object]] = field(default_factory=list)
    agents: list[dict[str, object]] = field(default_factory=list)
    fail_close: set[str] = field(default_factory=set)
    fail_pane_list: bool = False
    closed_cmds: list[list[str]] = field(default_factory=list)

    def _close_pane(self, args: Sequence[str]) -> CommandResult:
        pid = args[2] if len(args) > 2 else ""
        if pid in self.fail_close:
            return CommandResult(1, "", f"cannot close {pid}")
        self.closed_cmds.append(list(args))
        return CommandResult(0, json.dumps({"result": {}}), "")

    def __call__(self, args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("pane", "close"):
            return self._close_pane(args)
        if head == ("pane", "list") and self.fail_pane_list:
            return CommandResult(1, "", "herdr unavailable")
        lists: dict[tuple[str, ...], dict[str, object]] = {
            ("workspace", "list"): {"workspaces": self.workspaces},
            ("pane", "list"): {"panes": self.panes},
            ("tab", "list"): {"tabs": self.tabs},
            ("agent", "list"): {"agents": self.agents},
        }
        return CommandResult(0, json.dumps({"result": lists.get(head, {})}), "")


def _base_workspaces() -> list[dict[str, object]]:
    return [
        {"workspace_id": wid, "label": lbl}
        for wid, lbl in (
            ("wAO", "ap:ao"),
            ("wGEN", "ao"),
            ("wLEG", "agent-runs:se-llm"),
            ("wOV", "oversee"),
            ("wDIV", "pd:ovr"),
            ("wLDIV", "ovr:ap"),
            ("wUSR", "se-llm"),
        )
    ]


def _pane(
    ws: str,
    pid: str,
    status: str = "idle",
    *,
    focused: bool = False,
    cwd: str = "",
    **extra: object,
) -> dict[str, object]:
    row: dict[str, object] = {
        "workspace_id": ws,
        "pane_id": pid,
        "agent_status": status,
        "focused": focused,
    }
    if cwd:
        row["cwd"] = cwd
    row.update(extra)
    return row


def test_clean_closes_finished_worker_panes_and_prunes_stale_sessions(
    tmp_path: Path,
) -> None:
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    parsed = parser.parse_args([])
    assert parsed.include_done is True
    assert parsed.idle_grace == "10m"
    assert parser.parse_args(["--keep-done"]).include_done is False
    assert parser.parse_args(["--idle-grace", "5m"]).idle_grace == "5m"

    state_dir = tmp_path / "state"
    sessions_dir = state_dir / "sessions"
    runs_dir = state_dir / "runs" / "r-live"
    sessions_dir.mkdir(parents=True)
    runs_dir.mkdir(parents=True)
    _ = (runs_dir / "run.json").write_text(
        json.dumps({"id": "r-live", "status": "running"}), encoding="utf-8"
    )
    old_stale = sessions_dir / "s-old.json"
    _ = old_stale.write_text(json.dumps({"run_id": "r-ended"}), encoding="utf-8")
    old_live = sessions_dir / "s-live.json"
    _ = old_live.write_text(json.dumps({"run_id": "r-live"}), encoding="utf-8")
    now = 1_700_000_000.0
    old_time = now - 10 * 86400
    os.utime(old_stale, (old_time, old_time))
    os.utime(old_live, (old_time, old_time))

    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO", "wAO:p1", "done"),
            _pane("wAO", "wAO:p2", "working"),
            _pane("wAO", "wAO:p3", "done", focused=True),
            _pane("wLEG", "wLEG:p1", "done"),
            _pane("wOV", "wOV:p1", "done"),
            _pane("wDIV", "wDIV:p1", "done"),
            _pane("wLDIV", "wLDIV:p1", "done"),
            _pane("wUSR", "wUSR:p1", "done"),
        ],
    )
    kept = clean.run_clean(
        clean.CleanOptions(session_age="7d", include_done=False, dry_run=True),
        now=now,
        runner=herdr,
        state_dir=state_dir,
    )
    assert kept.closed_panes == ()
    res = clean.run_clean(
        clean.CleanOptions(session_age="7d"), now=now, runner=herdr, state_dir=state_dir
    )
    assert res.closed_panes == ("wAO:p1", "wLEG:p1")
    assert herdr.closed_cmds == [
        ["pane", "close", "wAO:p1"],
        ["pane", "close", "wLEG:p1"],
    ]
    assert res.pruned_sessions == (old_stale,)
    assert not old_stale.exists()
    assert old_live.exists()


def test_clean_closes_idle_worker_with_deleted_worktree_immediately(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    repo = tmp_path / "repo"
    live_wt = repo / ".worktrees" / "dispatch-d-live"
    live_wt.mkdir(parents=True)
    gone_dispatch_wt = repo / ".worktrees" / "dispatch-d-gone"
    gone_run_wt = repo / ".worktrees" / "run-r-1-unit"

    dispatch_worktree_store.upsert_record(
        dispatch_worktree_store.DispatchWorktree(
            "d-live",
            "agent-practice",
            str(repo),
            str(live_wt),
            "dispatch/d-live",
            "abc",
            "ao-live",
            1000.0,
            "active",
        ),
        state_dir,
    )
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO", "wAO:p-gone-dispatch", cwd=str(gone_dispatch_wt)),
            _pane("wGEN", "wGEN:p-gone-run", cwd=str(gone_run_wt)),
            _pane("wAO", "wAO:p-live-wt", cwd=str(live_wt)),
            _pane("wAO", "wAO:p-focused-gone", focused=True, cwd=str(gone_dispatch_wt)),
        ],
    )
    res = clean.run_clean(
        clean.CleanOptions(include_done=True),
        now=1000.0,
        runner=herdr,
        state_dir=state_dir,
    )
    assert res.closed_panes == ("wAO:p-gone-dispatch", "wGEN:p-gone-run")
    assert set(clean_idle.load_idle_tracker(state_dir)) == {"wAO:p-live-wt"}


def test_clean_closes_idle_worker_for_ended_run_or_dispatch_immediately(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    repo = tmp_path / "repo"
    merged_wt = repo / ".worktrees" / "dispatch-d-merged"
    conflict_wt = repo / ".worktrees" / "dispatch-d-conflict"
    ended_run_wt = repo / ".worktrees" / "run-r-ended-alpha"
    live_run_wt = repo / ".worktrees" / "run-r-live-beta"
    for folder in (merged_wt, conflict_wt, ended_run_wt, live_run_wt):
        folder.mkdir(parents=True)

    for rid, status in (("r-ended", "ended"), ("r-live", "running")):
        run_dir = state_dir / "runs" / rid
        run_dir.mkdir(parents=True)
        _ = (run_dir / "run.json").write_text(
            json.dumps({"id": rid, "status": status}), encoding="utf-8"
        )
    sess_dir = state_dir / "sessions"
    sess_dir.mkdir(parents=True)
    _ = (sess_dir / "sess-ended.json").write_text(
        json.dumps({"run_id": "r-ended"}), encoding="utf-8"
    )
    briefs_dir = state_dir / "briefs"
    briefs_dir.mkdir(parents=True)
    _ = (briefs_dir / "agent-practice.json").write_text(
        json.dumps([{"id": "b-1", "run_id": "d-brief-done"}]), encoding="utf-8"
    )
    for did, wt, who, st in (
        ("d-merged", merged_wt, "ao-merged-worker", "merged"),
        ("d-conflict", conflict_wt, "ao-conflict-worker", "conflict"),
    ):
        dispatch_worktree_store.upsert_record(
            dispatch_worktree_store.DispatchWorktree(
                did,
                "agent-practice",
                str(repo),
                str(wt),
                f"dispatch/{did}",
                "abc",
                who,
                1000.0,
                st,
            ),
            state_dir,
        )

    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO", "wAO:p-merged", cwd=str(repo)),
            _pane("wAO", "wAO:p-conflict", cwd=str(conflict_wt)),
            _pane("wAO", "wAO:p-ended-wt", cwd=str(ended_run_wt)),
            _pane("wAO", "wAO:p-ended-tok", cwd=str(repo), tokens={"run": "r-ended"}),
            _pane(
                "wGEN",
                "wGEN:p-ended-sess",
                cwd=str(repo),
                agent_session={"value": "sess-ended"},
            ),
            _pane(
                "wGEN",
                "wGEN:p-brief-done",
                cwd=str(repo),
                tokens={"dispatch": "d-brief-done"},
            ),
            _pane("wAO", "wAO:p-live-run", cwd=str(live_run_wt)),
        ],
        agents=[
            {"pane_id": "wAO:p-merged", "name": "ao-merged-worker"},
            {"pane_id": "wAO:p-conflict", "name": "ao-conflict-worker"},
        ],
    )
    res = clean.run_clean(
        clean.CleanOptions(include_done=True),
        now=1000.0,
        runner=herdr,
        state_dir=state_dir,
    )
    assert res.closed_panes == (
        "wAO:p-merged",
        "wAO:p-conflict",
        "wAO:p-ended-wt",
        "wAO:p-ended-tok",
        "wGEN:p-ended-sess",
        "wGEN:p-brief-done",
    )


def test_clean_idle_grace_period_tracking_resets_and_dry_run(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    repo = tmp_path / "repo"
    repo.mkdir()
    panes = [
        _pane("wGEN", "wGEN:p-stale", cwd=str(repo)),
        _pane("wAO", "wAO:p-active", cwd=str(repo)),
    ]
    agents: list[dict[str, object]] = [
        {"pane_id": "wGEN:p-stale", "name": "ao-audit-1", "state_change_seq": 10},
        {"pane_id": "wAO:p-active", "name": "ao-audit-2", "state_change_seq": 20},
    ]
    herdr = _FakeHerdr(workspaces=_base_workspaces(), panes=panes, agents=agents)
    opts = clean.CleanOptions(include_done=True, idle_grace="10m")

    dry = clean.run_clean(
        clean.CleanOptions(include_done=True, idle_grace="10m", dry_run=True),
        now=1000.0,
        runner=herdr,
        state_dir=state_dir,
    )
    assert dry.closed_panes == ()
    assert not (state_dir / "clean-idle.json").exists()

    assert (
        clean.run_clean(
            opts, now=1000.0, runner=herdr, state_dir=state_dir
        ).closed_panes
        == ()
    )
    assert set(clean_idle.load_idle_tracker(state_dir)) == {
        "wGEN:p-stale",
        "wAO:p-active",
    }

    agents[1]["state_change_seq"] = 22
    assert (
        clean.run_clean(
            opts, now=1500.0, runner=herdr, state_dir=state_dir
        ).closed_panes
        == ()
    )

    herdr.fail_pane_list = True
    assert (
        clean.run_clean(
            opts, now=1550.0, runner=herdr, state_dir=state_dir
        ).closed_panes
        == ()
    )
    assert set(clean_idle.load_idle_tracker(state_dir)) == {
        "wGEN:p-stale",
        "wAO:p-active",
    }
    herdr.fail_pane_list = False

    herdr.fail_close.add("wGEN:p-stale")
    failed = clean.run_clean(opts, now=1600.0, runner=herdr, state_dir=state_dir)
    assert failed.closed_panes == ()
    assert len(failed.skipped_errors) == 1
    assert "wGEN:p-stale" in clean_idle.load_idle_tracker(state_dir)
    herdr.fail_close.clear()

    retry = clean.run_clean(opts, now=1605.0, runner=herdr, state_dir=state_dir)
    assert retry.closed_panes == ("wGEN:p-stale",)
    assert set(clean_idle.load_idle_tracker(state_dir)) == {"wAO:p-active"}

    panes.pop(0)
    agents.pop(0)
    expired = clean.run_clean(opts, now=2100.0, runner=herdr, state_dir=state_dir)
    assert expired.closed_panes == ("wAO:p-active",)
    assert clean_idle.load_idle_tracker(state_dir) == {}


def test_clean_never_touches_interactive_tabs_or_overseer_workspaces(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    repo = tmp_path / "repo"
    repo.mkdir()
    interactive_store.record_session(
        interactive_store.InteractiveSession(
            "tracked-int",
            "int:tracked-int",
            "agent-practice",
            "wAO",
            "wAO:p-int-tracked",
            "ao-int-1",
            str(repo),
            "build",
            1000.0,
            str(state_dir / "prompts" / "handoff-int-tracked.md"),
        ),
        state_dir=state_dir,
    )
    gone_wt = str(repo / ".worktrees" / "dispatch-d-gone")
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        tabs=[
            {"tab_id": "wAO:t-int", "label": "int:design-chat"},
            {"tab_id": "wDIV:t-int", "label": "int:div-chat"},
        ],
        agents=[
            {"pane_id": "wAO:p-ovr-agent", "name": "ovr-ap"},
            {"pane_id": "wAO:p-oversee-agent", "name": "oversee"},
            {"pane_id": "wDIV:p-ovr", "name": "ovr-pd"},
            {"pane_id": "wOV:p-top", "name": "oversee"},
        ],
        panes=[
            _pane("wOV", "wOV:p-top", cwd=gone_wt),
            _pane("wDIV", "wDIV:p-ovr", cwd=gone_wt),
            _pane("wDIV", "wDIV:p-int", cwd=gone_wt, tab_id="wDIV:t-int"),
            _pane("wAO", "wAO:p-int-tab", cwd=gone_wt, tab_id="wAO:t-int"),
            _pane("wAO", "wAO:p-int-tracked", cwd=gone_wt),
            _pane("wAO", "wAO:p-ovr-agent", cwd=gone_wt),
            _pane("wAO", "wAO:p-oversee-agent", cwd=gone_wt),
            _pane("wUSR", "wUSR:p-usr", cwd=gone_wt),
        ],
    )
    for opts in (
        clean.CleanOptions(include_done=True, idle_grace="0s"),
        clean.CleanOptions(include_done=True, include_idle=True),
    ):
        res = clean.run_clean(opts, now=2000.0, runner=herdr, state_dir=state_dir)
        assert res.closed_panes == ()
        assert herdr.closed_cmds == []


def test_clean_idle_timer_resets_on_working_or_focus_and_honors_explicit_idle_since(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    repo = tmp_path / "repo"
    repo.mkdir()
    panes = [
        _pane("wAO", "wAO:p-work", cwd=str(repo)),
        _pane("wAO", "wAO:p-focus", cwd=str(repo)),
        _pane("wGEN", "wGEN:p-explicit", cwd=str(repo), idle_since=300.0),
    ]
    herdr = _FakeHerdr(workspaces=_base_workspaces(), panes=panes)
    opts = clean.CleanOptions(include_done=True, idle_grace="10m")

    first = clean.run_clean(opts, now=1000.0, runner=herdr, state_dir=state_dir)
    assert first.closed_panes == ("wGEN:p-explicit",)
    panes.pop(2)

    panes[0]["agent_status"] = "working"
    panes[1]["focused"] = True
    assert (
        clean.run_clean(
            opts, now=1300.0, runner=herdr, state_dir=state_dir
        ).closed_panes
        == ()
    )
    assert clean_idle.load_idle_tracker(state_dir) == {}

    panes[0]["agent_status"] = "idle"
    panes[1]["focused"] = False
    assert (
        clean.run_clean(
            opts, now=1400.0, runner=herdr, state_dir=state_dir
        ).closed_panes
        == ()
    )
    assert (
        clean.run_clean(
            opts, now=1999.0, runner=herdr, state_dir=state_dir
        ).closed_panes
        == ()
    )

    expired = clean.run_clean(opts, now=2000.0, runner=herdr, state_dir=state_dir)
    assert expired.closed_panes == ("wAO:p-work", "wAO:p-focus")


def test_cmd_clean_args_rejects_bad_idle_grace(monkeypatch: object) -> None:
    for var in (
        "AGENT_RUNS_UNIT",
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_MODE",
    ):
        monkeypatch.delenv(var, raising=False)  # type: ignore[attr-defined]
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    args = parser.parse_args(["--idle-grace", "bogus"])
    assert clean_cli.cmd_clean_args(args) == 2
