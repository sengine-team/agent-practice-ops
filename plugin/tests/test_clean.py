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
    message_stale,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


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
    pairs = (
        ("wAO", "ap:ao"),
        ("wGEN", "ao"),
        ("wLEG", "agent-runs:se-llm"),
        ("wOV", "oversee"),
        ("wDIV", "pd:ovr"),
        ("wLDIV", "ovr:ap"),
        ("wUSR", "se-llm"),
    )
    return [{"workspace_id": wid, "label": lbl} for wid, lbl in pairs]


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
        **({"cwd": cwd} if cwd else {}),
        **extra,
    }
    return row


def test_clean_closes_finished_worker_panes_and_prunes_stale_sessions(
    tmp_path: Path,
) -> None:
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    parsed = parser.parse_args([])
    assert (parsed.include_done, parsed.idle_grace) == (True, "10m")
    assert parser.parse_args(["--keep-done"]).include_done is False
    assert parser.parse_args(["--idle-grace", "5m"]).idle_grace == "5m"

    state_dir = tmp_path / "state"
    sessions_dir, runs_dir = state_dir / "sessions", state_dir / "runs/r-live"
    sessions_dir.mkdir(parents=True)
    runs_dir.mkdir(parents=True)
    _ = (runs_dir / "run.json").write_text(
        '{"id":"r-live","status":"running"}', "utf-8"
    )
    old_stale, old_live = sessions_dir / "s-old.json", sessions_dir / "s-live.json"
    _ = old_stale.write_text('{"run_id":"r-ended"}', "utf-8")
    _ = old_live.write_text('{"run_id":"r-live"}', "utf-8")
    now = 1_700_000_000.0
    old_t = now - 10 * 86400
    for f in (old_stale, old_live):
        os.utime(f, (old_t, old_t))

    p_rows = (
        ("wAO", "wAO:p1", "done", False),
        ("wAO", "wAO:p2", "working", False),
        ("wAO", "wAO:p3", "done", True),
        ("wLEG", "wLEG:p1", "done", False),
        ("wOV", "wOV:p1", "done", False),
        ("wDIV", "wDIV:p1", "done", False),
        ("wLDIV", "wLDIV:p1", "done", False),
        ("wUSR", "wUSR:p1", "done", False),
    )
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[_pane(w, p, s, focused=f) for w, p, s, f in p_rows],
    )
    k_opt = clean.CleanOptions(session_age="7d", include_done=False, dry_run=True)
    assert (
        clean.run_clean(k_opt, now=now, runner=herdr, state_dir=state_dir).closed_panes
        == ()
    )
    res = clean.run_clean(
        clean.CleanOptions(session_age="7d"), now=now, runner=herdr, state_dir=state_dir
    )
    assert (res.closed_panes, res.pruned_sessions) == (
        ("wAO:p1", "wLEG:p1"),
        (old_stale,),
    )
    assert herdr.closed_cmds == [
        ["pane", "close", "wAO:p1"],
        ["pane", "close", "wLEG:p1"],
    ]
    assert res.closure_lines == (
        "closed wAO:p1 (agent status done)",
        "closed wLEG:p1 (agent status done)",
    )
    assert (old_stale.exists(), old_live.exists()) == (False, True)


def test_clean_keeps_existing_general_staff_pane(tmp_path: Path) -> None:
    herdr = _FakeHerdr(
        workspaces=[{"workspace_id": "wPJ", "label": "oversee:ao"}],
        panes=[
            _pane("wPJ", "wPJ:p1", "unknown", tab_label="projects"),
            _pane("wPJ", "wPJ:p2", "done", tab_label="ao:repo:investigate"),
        ],
    )
    _ = clean.run_clean(clean.CleanOptions(), now=100, runner=herdr, state_dir=tmp_path)
    herdr.panes.pop()
    _ = clean.run_clean(clean.CleanOptions(), now=900, runner=herdr, state_dir=tmp_path)
    assert herdr.closed_cmds == [["pane", "close", "wPJ:p2"]]


def test_clean_closes_idle_worker_with_deleted_worktree_immediately(
    tmp_path: Path,
) -> None:
    st_dir, repo = tmp_path / "state", tmp_path / "repo"
    live_wt = repo / ".worktrees/dispatch-d-live"
    live_wt.mkdir(parents=True)
    gone_d, gone_r = (
        repo / ".worktrees/dispatch-d-gone",
        repo / ".worktrees/run-r-1-unit",
    )
    rec = dispatch_worktree_store.DispatchWorktree(
        "d-live",
        "agent-practice",
        str(repo),
        str(live_wt),
        "dispatch/d-live",
        "abc",
        "ao-live",
        1000.0,
        "active",
    )
    dispatch_worktree_store.upsert_record(rec, st_dir)
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO", "wAO:p-gone-dispatch", cwd=str(gone_d)),
            _pane("wGEN", "wGEN:p-gone-run", cwd=str(gone_r)),
            _pane("wAO", "wAO:p-live-wt", cwd=str(live_wt)),
            _pane("wAO", "wAO:p-focused-gone", focused=True, cwd=str(gone_d)),
        ],
    )
    res = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert res.closed_panes == ("wAO:p-gone-dispatch", "wGEN:p-gone-run")
    assert set(clean_idle.load_idle_tracker(st_dir)) == {"wAO:p-live-wt"}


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
        rdir = state_dir / "runs" / rid
        rdir.mkdir(parents=True)
        _ = (rdir / "run.json").write_text(
            f'{{"id":"{rid}","status":"{status}"}}', "utf-8"
        )
    for rel, body in (
        ("sessions/sess-ended.json", '{"run_id":"r-ended"}'),
        (
            "briefs/agent-practice.json",
            '[{"id":"b-1","run_id":"d-brief-done","division":"agent-practice",'
            '"title":"Done","summary":"Gate passed","severity":"info","created":1000}]',
        ),
    ):
        p = state_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        _ = p.write_text(body, "utf-8")
    dwt = dispatch_worktree_store.DispatchWorktree
    for did, wt, who, st in (
        ("d-merged", merged_wt, "ao-merged-worker", "merged"),
        ("d-conflict", conflict_wt, "ao-conflict-worker", "conflict"),
    ):
        rec = dwt(
            did,
            "agent-practice",
            str(repo),
            str(wt),
            f"dispatch/{did}",
            "abc",
            who,
            1000.0,
            st,
        )
        dispatch_worktree_store.upsert_record(rec, state_dir)

    r_str = str(repo)
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO", "wAO:p-merged", cwd=r_str),
            _pane("wAO", "wAO:p-conflict", cwd=str(conflict_wt)),
            _pane("wAO", "wAO:p-ended-wt", cwd=str(ended_run_wt)),
            _pane("wAO", "wAO:p-ended-tok", cwd=r_str, tokens={"run": "r-ended"}),
            _pane(
                "wGEN",
                "wGEN:p-ended-sess",
                cwd=r_str,
                agent_session={"value": "sess-ended"},
            ),
            _pane(
                "wGEN",
                "wGEN:p-brief-done",
                cwd=r_str,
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
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=state_dir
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

    def run(opts_: clean.CleanOptions, ts: float) -> clean.CleanResult:
        return clean.run_clean(opts_, now=ts, runner=herdr, state_dir=state_dir)

    opts = clean.CleanOptions(include_done=True, idle_grace="10m")

    dry = run(
        clean.CleanOptions(include_done=True, idle_grace="10m", dry_run=True), 1000.0
    )
    assert (dry.closed_panes, (state_dir / "clean-idle.json").exists()) == ((), False)

    assert run(opts, 1000.0).closed_panes == ()
    assert set(clean_idle.load_idle_tracker(state_dir)) == {
        "wGEN:p-stale",
        "wAO:p-active",
    }

    agents[1]["state_change_seq"] = 22
    assert run(opts, 1500.0).closed_panes == ()

    herdr.fail_pane_list = True
    assert run(opts, 1550.0).closed_panes == ()
    assert set(clean_idle.load_idle_tracker(state_dir)) == {
        "wGEN:p-stale",
        "wAO:p-active",
    }
    herdr.fail_pane_list = False

    herdr.fail_close.add("wGEN:p-stale")
    failed = run(opts, 1600.0)
    assert (failed.closed_panes, len(failed.skipped_errors)) == ((), 1)
    assert "wGEN:p-stale" in clean_idle.load_idle_tracker(state_dir)
    herdr.fail_close.clear()

    res = run(opts, 1605.0)
    assert res.closed_panes == ("wGEN:p-stale",)
    assert res.closure_lines == ("closed wGEN:p-stale (idle grace expired)",)
    assert set(clean_idle.load_idle_tracker(state_dir)) == {"wAO:p-active"}

    panes.pop(0)
    agents.pop(0)
    assert run(opts, 2100.0).closed_panes == ("wAO:p-active",)
    assert clean_idle.load_idle_tracker(state_dir) == {}


def test_clean_never_touches_interactive_tabs_or_overseer_workspaces(
    tmp_path: Path,
) -> None:
    st_dir, repo = tmp_path / "state", tmp_path / "repo"
    repo.mkdir()
    hp = str(st_dir / "prompts/handoff-int-tracked.md")
    sess = interactive_store.InteractiveSession(
        "tracked-int",
        "int:tracked-int",
        "ap",
        "wAO",
        "wAO:p-int-tracked",
        "ao-int-1",
        str(repo),
        "build",
        1000.0,
        hp,
    )
    interactive_store.record_session(sess, state_dir=st_dir)
    gone_wt = str(repo / ".worktrees/dispatch-d-gone")
    ag_specs = (
        ("wAO:p-ovr-agent", "ovr-ap"),
        ("wAO:p-oversee-agent", "oversee"),
        ("wDIV:p-ovr", "ovr-pd"),
        ("wOV:p-top", "oversee"),
    )
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        tabs=[
            {"tab_id": "wAO:t-int", "label": "int:design-chat"},
            {"tab_id": "wDIV:t-int", "label": "int:div-chat"},
        ],
        agents=[{"pane_id": p, "name": n} for p, n in ag_specs],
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
        clean.CleanOptions(idle_grace="0s"),
        clean.CleanOptions(include_idle=True),
    ):
        res = clean.run_clean(opts, now=2000.0, runner=herdr, state_dir=st_dir)
        assert (res.closed_panes, herdr.closed_cmds) == ((), [])


def test_clean_idle_timer_resets_on_working_or_focus_and_honors_explicit_idle_since(
    tmp_path: Path,
) -> None:
    st_dir, repo = tmp_path / "state", tmp_path / "repo"
    repo.mkdir()
    panes = [
        _pane("wAO", "wAO:p-work", cwd=str(repo)),
        _pane("wAO", "wAO:p-focus", cwd=str(repo)),
        _pane("wGEN", "wGEN:p-explicit", cwd=str(repo), idle_since=300.0),
    ]
    herdr = _FakeHerdr(workspaces=_base_workspaces(), panes=panes)
    opts = clean.CleanOptions(idle_grace="10m")

    def sweep(ts: float) -> tuple[str, ...]:
        return clean.run_clean(
            opts, now=ts, runner=herdr, state_dir=st_dir
        ).closed_panes

    assert sweep(1000.0) == ("wGEN:p-explicit",)
    panes.pop(2)
    panes[0]["agent_status"], panes[1]["focused"] = "working", True
    assert (sweep(1300.0), clean_idle.load_idle_tracker(st_dir)) == ((), {})
    panes[0]["agent_status"], panes[1]["focused"] = "idle", False
    assert (sweep(1400.0), sweep(1999.0)) == ((), ())
    assert sweep(2000.0) == ("wAO:p-work", "wAO:p-focus")


def test_clean_prunes_stale_duplicate_and_bare_shell_oversee_tabs(
    tmp_path: Path,
) -> None:
    st_dir = tmp_path / "state"
    t_specs = (
        ("wDIV:t1", "pd:ovr"),
        ("wDIV:t2", "pd:ovr"),
        ("wDIV:t3", "my-repo"),
        ("wDIV:t4", "int:pair"),
        ("wLDIV:t1", "my-repo"),
        ("wLDIV:t2", "ovr:ap"),
    )
    p_specs = (
        ("wDIV", "wDIV:p1", "unknown", False, "wDIV:t1"),
        ("wDIV", "wDIV:p2", "idle", False, "wDIV:t2"),
        ("wDIV", "wDIV:p3", "unknown", False, "wDIV:t3"),
        ("wDIV", "wDIV:p4", "unknown", False, "wDIV:t4"),
        ("wDIV", "wDIV:p5", "unknown", True, ""),
        ("wLDIV", "wLDIV:p1", "unknown", False, "wLDIV:t1"),
        ("wLDIV", "wLDIV:p2", "unknown", False, "wLDIV:t2"),
        ("wOV", "wOV:p1", "unknown", False, ""),
    )
    panes = [_pane(w, p, s, focused=f, tab_id=t) for w, p, s, f, t in p_specs]
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        tabs=[{"tab_id": t, "label": lbl} for t, lbl in t_specs],
        agents=[{"pane_id": "wDIV:p2", "name": "ovr-pd"}],
        panes=panes,
    )
    want = ("wDIV:p1", "wDIV:p3", "wLDIV:p1")
    dry_opt = clean.CleanOptions(dry_run=True)
    dry = clean.run_clean(dry_opt, now=1000.0, runner=herdr, state_dir=st_dir)
    assert (dry.closed_panes, herdr.closed_cmds) == (want, [])
    real = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert real.closed_panes == want
    kept = ("wDIV:p2", "wDIV:p4", "wDIV:p5", "wLDIV:p2", "wOV:p1")
    assert all(["pane", "close", p] not in herdr.closed_cmds for p in kept)


def test_clean_reports_stale_messages_without_failing(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))  # type: ignore[attr-defined]
    from agent_ops import message_receipts

    _ = message_stale.check_stale
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    held = message_receipts.open_receipt(
        message_receipts.NewReceipt(
            "worker-1", "four word subject here", "body text", "auto", "idle-only", 1
        ),
        now=10.0,
        root=state_dir,
    )
    _ = message_receipts.update_receipt(
        held, message_receipts.ReceiptUpdate(state="held"), root=state_dir
    )
    herdr = _FakeHerdr(workspaces=_base_workspaces(), panes=[])
    res = clean.run_clean(
        clean.CleanOptions(dry_run=True), now=80.0, runner=herdr, state_dir=state_dir
    )
    assert any(line.startswith("message: stale") for line in res.closure_lines)
    assert res.skipped_errors == ()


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
    assert clean_cli.cmd_clean_args(parser.parse_args(["--idle-grace", "bogus"])) == 2


def test_clean_sweeps_remote_offload_herdr_machines_without_pane_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import briefs

    st_dir, repo = tmp_path / "state" / "agent-ops", tmp_path / "repo"
    repo.mkdir()
    cfg = tmp_path / "config" / "agent-practice"
    cfg.mkdir(parents=True)
    _ = (cfg / "host.toml").write_text(
        '[[offload]]\nname = "desk-a"\nenabled = true\nherdr_machine = "desk-a-herdr"\n\n'
        '[[offload]]\nname = "desk-down"\nenabled = true\nherdr_machine = "down-herdr"\n\n'
        '[[offload]]\nname = "desk-off"\nenabled = false\nherdr_machine = "off-herdr"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    dispatches = st_dir / "dispatches"
    dispatches.mkdir(parents=True)
    for did, mach, pane, ag in (
        ("d-loc", "local", "w3:p2", "ao-local-1"),
        ("d-rem-hold", "desk-a", "w3:p2", "ao-remote-1"),
        ("d-rem-done", "desk-a", "w3:p3", "ao-remote-done"),
    ):
        row = {
            "dispatch_id": did,
            "division": "sys",
            "repo": str(repo),
            "mode": "investigate",
            "agent": ag,
            "pane": pane,
            "machine": mach,
        }
        _ = (dispatches / f"{did}.json").write_text(json.dumps(row), encoding="utf-8")
    _ = briefs.add_brief(
        briefs.BriefInput("sys", "Local done", "ok", "info", run_id="d-loc")
    )
    _ = briefs.add_brief(
        briefs.BriefInput("sys", "Remote done", "ok", "info", run_id="d-rem-done")
    )
    entry = clean_idle.IdleEntry("down-herdr/w9:p1", 500.0)
    clean_idle.save_idle_tracker(st_dir, {"down-herdr/w9:p1": entry})

    local_h = _FakeHerdr(
        workspaces=[{"workspace_id": "w3", "label": "sys:ao"}],
        agents=[{"pane_id": "w3:p2", "name": "ao-local-1"}],
        panes=[_pane("w3", "w3:p2", cwd=str(repo), idle_since=100.0)],
    )
    remote_h = _FakeHerdr(
        workspaces=[{"workspace_id": "w3", "label": "sys:ao"}],
        agents=[
            {"pane_id": "w3:p2", "name": "ao-remote-1"},
            {"pane_id": "w3:p3", "name": "ao-remote-done"},
        ],
        panes=[
            _pane(
                "w3",
                "w3:p2",
                cwd="/mnt/data/offload/dispatch-d-rem-hold",
                idle_since=100.0,
            ),
            _pane(
                "w3",
                "w3:p3",
                cwd="/mnt/data/offload/dispatch-d-rem-done",
                idle_since=100.0,
            ),
        ],
    )
    queried: list[list[str]] = []

    def multi_herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        queried.append(cmd)
        if cmd[:2] == ["--machine", "desk-a-herdr"]:
            return remote_h(cmd[2:])
        if cmd[:2] == ["--machine", "down-herdr"]:
            return CommandResult(1, "", "ssh unreachable")
        if cmd[:2] == ["--machine", "off-herdr"]:
            raise AssertionError("disabled offload host must not be queried")
        return local_h(cmd)

    res = clean.run_clean(
        clean.CleanOptions(idle_grace="10m"),
        now=2000.0,
        runner=multi_herdr,
        state_dir=st_dir,
    )
    assert res.closed_panes == ("w3:p2", "desk-a-herdr/w3:p3")
    assert res.held_panes == ("desk-a-herdr/w3:p2",)
    assert res.held_lines == (
        "skipped desk-a-herdr/w3:p2 (missing completion receipt)",
    )
    assert ["pane", "close", "w3:p2"] in queried
    assert ["--machine", "desk-a-herdr", "pane", "close", "w3:p3"] in queried
    assert ["--machine", "desk-a-herdr", "pane", "close", "w3:p2"] not in queried
    assert clean_idle.load_idle_tracker(st_dir).get("down-herdr/w9:p1") == entry
