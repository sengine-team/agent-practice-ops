"""Unit tests for ``agent-ops clean`` worker pane cleanup and session pruning."""

from __future__ import annotations

import argparse
import json
import os
from typing import TYPE_CHECKING

from _clean_helpers import FakeHerdr as _FakeHerdr
from _clean_helpers import make_worktree, pane
from agent_ops import (
    briefs,
    clean,
    clean_cli,
    clean_idle,
    clean_remote,
    handoffs,
    interactive_store,
    message_stale,
)
from agent_ops.clean_remote import remote_dirty
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _base_workspaces() -> list[dict[str, object]]:
    wids = ["wAO", "wGEN", "wLEG", "wOV", "wDIV", "wLDIV", "wUSR"]
    lbls = ["ap:ao", "ao", "agent-runs:se-llm", "oversee", "pd:ovr", "ovr:ap", "se-llm"]
    return [{"workspace_id": w, "label": x} for w, x in zip(wids, lbls, strict=True)]


def _pane(pid: str, status: str = "idle", **extra: object) -> dict[str, object]:
    return pane(pid, status, **extra)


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
        ("wAO:p1", "done", False),
        ("wAO:p2", "working", False),
        ("wAO:p3", "done", True),
        ("wLEG:p1", "done", False),
        ("wOV:p1", "done", False),
        ("wDIV:p1", "done", False),
        ("wLDIV:p1", "done", False),
        ("wUSR:p1", "done", False),
    )
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[_pane(p, s, focused=f) for p, s, f in p_rows],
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
        ("wAO:p1", "wAO:p3", "wLEG:p1"),
        (old_stale,),
    )
    assert res.closure_lines == (
        "closed wAO:p1 (agent status done)",
        "closed wAO:p3 (agent status done)",
        "closed wLEG:p1 (agent status done)",
    )
    assert (old_stale.exists(), old_live.exists()) == (False, True)


def test_clean_keeps_existing_general_staff_pane(tmp_path: Path) -> None:
    herdr = _FakeHerdr(
        workspaces=[{"workspace_id": "wPJ", "label": "oversee:ao"}],
        panes=[
            _pane("wPJ:p1", "unknown", tab_label="projects"),
            _pane("wPJ:p2", "done", tab_label="ao:repo:investigate"),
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
    live_wt = make_worktree(st_dir, repo, "d-live")
    gone_d = repo / ".worktrees/dispatch-d-gone"
    gone_r = repo / ".worktrees/run-r-1-unit"
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO:p-gone-dispatch", "unknown", cwd=str(gone_d)),
            _pane("wGEN:p-gone-run", cwd=str(gone_r)),
            _pane("wAO:p-live-wt", cwd=str(live_wt)),
            _pane("wAO:p-focused-gone", focused=True, cwd=str(gone_d)),
        ],
        agents=[{"pane_id": "wAO:p-gone-dispatch", "name": "ao-gone"}],
    )
    res = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert res.closed_panes[:2] == ("wAO:p-gone-dispatch", "wGEN:p-gone-run")
    assert res.closed_panes[2:] == ("wAO:p-focused-gone",)
    assert set(clean_idle.load_idle_tracker(st_dir)) == {"wAO:p-live-wt"}


def test_clean_closes_idle_worker_for_ended_run_or_dispatch_immediately(
    tmp_path: Path,
) -> None:
    state_dir, repo = tmp_path / "state", tmp_path / "repo"
    _ = make_worktree(state_dir, repo, "d-merged", "merged")
    conflict_wt = make_worktree(state_dir, repo, "d-conflict", "conflict")
    ended_run_wt = repo / ".worktrees/run-r-ended-alpha"
    live_run_wt = repo / ".worktrees/run-r-live-beta"
    for folder in (ended_run_wt, live_run_wt):
        folder.mkdir(parents=True)
    for rid, status in (("r-ended", "ended"), ("r-live", "running")):
        (rdir := state_dir / "runs" / rid).mkdir(parents=True)
        _ = (rdir / "run.json").write_text(f'{{"id":"{rid}","status":"{status}"}}')
    for rel, body in (
        ("sessions/sess-ended.json", '{"run_id":"r-ended"}'),
        (
            "briefs/agent-practice.json",
            '[{"id":"b-1","run_id":"d-brief-done","division":"agent-practice",'
            '"title":"Done","summary":"Gate passed","severity":"info","created":1000}]',
        ),
    ):
        (p := state_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        _ = p.write_text(body, "utf-8")
    r_str = str(repo)
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        panes=[
            _pane("wAO:p-merged", "unknown", cwd=r_str),
            _pane("wAO:p-conflict", cwd=str(conflict_wt)),
            _pane("wAO:p-ended-wt", cwd=str(ended_run_wt)),
            _pane("wAO:p-ended-tok", cwd=r_str, tokens={"run": "r-ended"}),
            _pane(
                "wGEN:p-ended-sess", cwd=r_str, agent_session={"value": "sess-ended"}
            ),
            _pane("wGEN:p-brief-done", cwd=r_str, tokens={"dispatch": "d-brief-done"}),
            _pane("wAO:p-live-run", cwd=str(live_run_wt)),
        ],
        agents=[
            {"pane_id": "wAO:p-merged", "name": "ao-d-merged"},
            {"pane_id": "wAO:p-conflict", "name": "ao-d-conflict"},
        ],
    )
    res = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=state_dir
    )
    want = "wAO:p-merged wAO:p-conflict wAO:p-ended-wt wAO:p-ended-tok wGEN:p-ended-sess wGEN:p-brief-done"
    assert res.closed_panes == tuple(want.split())


def test_clean_idle_grace_period_tracking_resets_and_dry_run(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    repo = tmp_path / "repo"
    repo.mkdir()
    panes = [
        _pane("wGEN:p-stale", cwd=str(repo)),
        _pane("wAO:p-active", cwd=str(repo)),
    ]
    agents: list[dict[str, object]] = [
        {"pane_id": "wGEN:p-stale", "name": "ao-audit-1", "state_change_seq": 10},
        {"pane_id": "wAO:p-active", "name": "ao-audit-2", "state_change_seq": 20},
    ]
    herdr = _FakeHerdr(workspaces=_base_workspaces(), panes=panes, agents=agents)

    def run(opts_: clean.CleanOptions, ts: float) -> clean.CleanResult:
        return clean.run_clean(opts_, now=ts, runner=herdr, state_dir=state_dir)

    opts = clean.CleanOptions(include_done=True, idle_grace="10m")

    def tracked() -> set[str]:
        return set(clean_idle.load_idle_tracker(state_dir))

    dry = run(
        clean.CleanOptions(include_done=True, idle_grace="10m", dry_run=True), 1000.0
    )
    assert (dry.closed_panes, (state_dir / "clean-idle.json").exists()) == ((), False)
    assert (run(opts, 1000.0).closed_panes, tracked()) == (
        (),
        {"wGEN:p-stale", "wAO:p-active"},
    )
    agents[1]["state_change_seq"] = 22
    assert run(opts, 1500.0).closed_panes == ()
    herdr.fail_pane_list = True
    assert (run(opts, 1550.0).closed_panes, tracked()) == (
        (),
        {"wGEN:p-stale", "wAO:p-active"},
    )
    herdr.fail_pane_list = False
    herdr.fail_close.add("wGEN:p-stale")
    failed = run(opts, 1600.0)
    assert (failed.closed_panes, len(failed.skipped_errors)) == (("wAO:p-active",), 1)
    assert clean_idle.load_idle_tracker(state_dir)["wGEN:p-stale"].since == 1000.0
    herdr.fail_close.clear()
    panes.pop(1)
    agents.pop(1)
    res = run(opts, 1605.0)
    assert (res.closed_panes, tracked()) == (("wGEN:p-stale",), set())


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
    gw = str(repo / ".worktrees/dispatch-d-gone")
    ag_p = ["wAO:p-ovr-agent", "wAO:p-oversee-agent", "wDIV:p-ovr", "wOV:p-top"]
    ag_n = ["ovr-ap", "oversee", "ovr-pd", "oversee"]
    p_ids = [*ag_p, "wAO:p-int-tracked", "wUSR:p-usr"]
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        tabs=[
            {"tab_id": "wAO:t-int", "label": "int:design-chat"},
            {"tab_id": "wDIV:t-int", "label": "int:div-chat"},
        ],
        agents=[{"pane_id": p, "name": n} for p, n in zip(ag_p, ag_n, strict=True)],
        panes=[
            *(_pane(p, cwd=gw) for p in p_ids),
            _pane("wDIV:p-int", cwd=gw, tab_id="wDIV:t-int"),
            _pane("wAO:p-int-tab", cwd=gw, tab_id="wAO:t-int"),
        ],
    )
    for opts in (
        clean.CleanOptions(idle_grace="0s"),
        clean.CleanOptions(include_idle=True),
    ):
        res = clean.run_clean(opts, now=2000.0, runner=herdr, state_dir=st_dir)
        assert (res.closed_panes, herdr.closed_cmds) == ((), [])


def test_clean_idle_timer_resets_on_working_not_focus_and_honors_explicit_idle_since(
    tmp_path: Path,
) -> None:
    st_dir, repo = tmp_path / "state", tmp_path / "repo"
    repo.mkdir()
    panes = [
        _pane("wAO:p-work", cwd=str(repo)),
        _pane("wAO:p-focus", cwd=str(repo)),
        _pane("wGEN:p-explicit", cwd=str(repo), idle_since=300.0),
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
    assert sweep(1300.0) == ()
    kept = clean_idle.load_idle_tracker(st_dir)["wAO:p-focus"]
    assert (kept.since, sweep(1600.0)) == (1000.0, ("wAO:p-focus",))
    panes[0]["agent_status"] = "idle"
    panes.pop(1)
    assert (sweep(1600.0), sweep(2200.0)) == ((), ("wAO:p-work",))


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
        ("wDIV:p1", "unknown", False, "wDIV:t1"),
        ("wDIV:p2", "idle", False, "wDIV:t2"),
        ("wDIV:p3", "unknown", False, "wDIV:t3"),
        ("wDIV:p4", "unknown", False, "wDIV:t4"),
        ("wDIV:p5", "unknown", True, ""),
        ("wLDIV:p1", "unknown", False, "wLDIV:t1"),
        ("wLDIV:p2", "unknown", False, "wLDIV:t2"),
        ("wOV:p1", "unknown", False, ""),
    )
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        tabs=[{"tab_id": t, "label": lbl} for t, lbl in t_specs],
        agents=[{"pane_id": "wDIV:p2", "name": "ovr-pd"}],
        panes=[_pane(p, s, focused=f, tab_id=t) for p, s, f, t in p_specs],
    )
    want = ("wDIV:p1", "wDIV:p3", "wLDIV:p1")
    dry = clean.run_clean(
        clean.CleanOptions(dry_run=True), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert (dry.closed_panes, herdr.closed_cmds) == (want, [])
    real = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert real.closed_panes == want
    kept = ("wDIV:p2", "wDIV:p4", "wDIV:p5", "wLDIV:p2", "wOV:p1")
    assert all(["pane", "close", p] not in herdr.closed_cmds for p in kept)


def test_clean_reports_stale_messages_without_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    from agent_ops import message_receipts

    _ = message_stale.check_stale
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    nr = message_receipts.NewReceipt(
        "worker-1", "four word subject here", "body text", "auto", "idle-only", 1
    )
    held = message_receipts.open_receipt(nr, now=10.0, root=state_dir)
    _ = message_receipts.update_receipt(
        held, message_receipts.ReceiptUpdate(state="held"), root=state_dir
    )
    herdr = _FakeHerdr(workspaces=_base_workspaces(), panes=[])
    for dry_run in (True, False):
        opts = clean.CleanOptions(dry_run=dry_run)
        res = clean.run_clean(opts, now=80.0, runner=herdr, state_dir=state_dir)
        assert any(line.startswith("message: stale") for line in res.closure_lines)
        stored = message_receipts.load_receipt(held.id, root=state_dir)
        state = stored.escalation_state if stored is not None else None
        assert (res.skipped_errors, state) == ((), "none")


_ORCH_ENV = [
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_OPS_MODE",
    "AGENT_RUNS_MODE",
]


def test_cmd_clean_args_rejects_bad_idle_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    for v in _ORCH_ENV:
        monkeypatch.delenv(v, raising=False)
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    assert clean_cli.cmd_clean_args(parser.parse_args(["--idle-grace", "bogus"])) == 2


def test_clean_sweeps_remote_offload_herdr_machines_without_pane_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, repo = tmp_path / "state" / "agent-ops", tmp_path / "repo"
    repo.mkdir()
    cfg = tmp_path / "config" / "agent-practice"
    cfg.mkdir(parents=True)
    _ = (cfg / "host.toml").write_text(
        '[[offload]]\nname = "desk-a"\nenabled = true\nherdr_machine = "desk-a-herdr"\n'
        'ssh_host = "desk-a.example"\nworkspace_root = "/mnt/data/offload"\n\n'
        '[[offload]]\nname = "desk-down"\nenabled = true\nherdr_machine = "down-herdr"\n\n'
        '[[offload]]\nname = "desk-off"\nenabled = false\nherdr_machine = "off-herdr"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    dispatches = st_dir / "dispatches"
    dispatches.mkdir(parents=True)
    common = {"division": "sys", "repo": str(repo), "mode": "investigate"}
    for did, mach, pid, ag in (
        ("d-loc", "local", "w3:p2", "ao-local-1"),
        ("d-rem-hold", "desk-a", "w3:p2", "ao-remote-1"),
        ("d-rem-done", "desk-a", "w3:p3", "ao-remote-done"),
    ):
        row = common | {"dispatch_id": did, "agent": ag, "pane": pid, "machine": mach}
        _ = (dispatches / f"{did}.json").write_text(json.dumps(row), encoding="utf-8")
    for did in ("d-loc", "d-rem-done"):
        _ = briefs.add_brief(briefs.BriefInput("sys", "Done", "ok", "info", run_id=did))
    entry = clean_idle.IdleEntry("down-herdr/w9:p1", 500.0)
    clean_idle.save_idle_tracker(st_dir, {"down-herdr/w9:p1": entry})

    local_h = _FakeHerdr(
        workspaces=[{"workspace_id": "w3", "label": "sys:ao"}],
        agents=[{"pane_id": "w3:p2", "name": "ao-local-1"}],
        panes=[_pane("w3:p2", cwd=str(repo), idle_since=100.0)],
    )
    remote_h = _FakeHerdr(
        workspaces=[{"workspace_id": "w3", "label": "sys:ao"}],
        agents=[
            {"pane_id": "w3:p2", "name": "ao-remote-1"},
            {"pane_id": "w3:p3", "name": "ao-remote-done"},
        ],
        panes=[
            _pane(
                "w3:p2",
                "done",
                cwd="/mnt/data/offload/dispatch-d-rem-hold",
                idle_since=100.0,
            ),
            _pane(
                "w3:p3",
                "idle",
                cwd="/mnt/data/offload/dispatch-d-rem-done",
                idle_since=1900.0,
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
        assert cmd[:2] != ["--machine", "off-herdr"]
        return local_h(cmd)

    def ssh(args: Sequence[str]) -> CommandResult:
        queried.append(list(args[-2:]))
        out = " M f\n" if "dirty" in args[-1] else ""
        return CommandResult(255 if args[-2] == "down" else 0, out, "")

    only_peer_ssh = {"peer-ssh": ssh}
    monkeypatch.setattr(clean_remote, "make_runner", lambda p, **_k: only_peer_ssh[p])
    res = clean.run_clean(
        clean.CleanOptions(idle_grace="10m"),
        now=2000.0,
        runner=multi_herdr,
        state_dir=st_dir,
    )
    assert res.closed_panes == ("w3:p2", "desk-a-herdr/w3:p3")
    assert any(
        "--no-optional-locks" in c[-1] and "d-rem-done" in c[-1] for c in queried
    )
    r, hs = "/m/off", ("a", "down", "", "x", "a")
    cs = (f"{r}/w",) * 3 + ("/home/u", "/r/.worktrees/dirty")
    assert [remote_dirty(h, r, [c]) for h, c in zip(hs, cs, strict=True)] == [
        False,
        True,
        True,
        False,
        True,
    ]
    assert "closed desk-a-herdr/w3:p3 (dispatch ended)" in res.closure_lines
    assert res.held_panes == ("desk-a-herdr/w3:p2",)
    assert res.held_lines == (
        "skipped desk-a-herdr/w3:p2 (missing completion receipt)",
    )
    assert ["pane", "close", "w3:p2"] in queried
    assert ["--machine", "desk-a-herdr", "pane", "close", "w3:p3"] in queried
    assert ["--machine", "desk-a-herdr", "pane", "close", "w3:p2"] not in queried
    assert clean_idle.load_idle_tracker(st_dir).get("down-herdr/w9:p1") == entry


def test_clean_shutdown_all_preview_apply_and_oversee_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for v in _ORCH_ENV:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    st_dir, repo = tmp_path / "state" / "agent-ops", tmp_path / "repo"
    wt = make_worktree(st_dir, repo, "d-open")
    _ = briefs.add_brief(
        briefs.BriefInput("ap", "Wait", "open", "blocker", run_id="d-open")
    )
    sess_f = st_dir / "sessions" / "old.json"
    sess_f.parent.mkdir(parents=True, exist_ok=True)
    _ = sess_f.write_text('{"run_id":"r-old"}', "utf-8")
    os.utime(sess_f, (10.0, 10.0))
    ag_p = ["wAO:p-open", "wDIV:p-lead", "wOV:p-top"]
    ag_n = ["ao-d-open", "ovr-pd", "oversee"]
    herdr = _FakeHerdr(
        workspaces=_base_workspaces(),
        tabs=[{"tab_id": "wDIV:t-int", "label": "int:chat"}],
        agents=[{"pane_id": p, "name": n} for p, n in zip(ag_p, ag_n, strict=True)],
        panes=[
            _pane("wAO:p-work", "working"),
            _pane("wAO:p-idle", "idle"),
            _pane("wAO:p-done", "done", focused=True),
            _pane("wAO:p-open", "done", cwd=str(wt)),
            _pane("wDIV:p-lead", "working", focused=True),
            _pane("wOV:p-top", "idle", focused=True),
            _pane("wDIV:p-int", "working", tab_id="wDIV:t-int"),
            _pane("wUSR:p-usr", "done"),
        ],
    )
    restarts, real_mk = list[str](), clean.make_runner
    monkeypatch.setattr(
        clean, "make_runner", lambda p: herdr if p == "herdr" else real_mk(p)
    )
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)

    def run_cli(argv: list[str], tag: str) -> str:
        def _restart() -> int:
            restarts.append(tag)
            return 0

        assert not clean_cli.cmd_clean_args(
            parser.parse_args(argv), restart_oversee=_restart
        )
        return capsys.readouterr().out

    prev_out = run_cli(["--shutdown-all"], "preview")
    assert "would restart fresh oversee waiting on owner instructions" in prev_out
    prev_ok = (herdr.closed_cmds, restarts, wt.exists(), sess_f.exists())
    assert prev_ok == ([], [], True, True)
    assert handoffs.list_handoffs("oversee", inbox=True) == []
    apply_out = run_cli(["--shutdown-all", "--apply"], "apply")
    want = ["wAO:p-work", "wAO:p-idle", "wAO:p-done", *ag_p]
    assert herdr.closed == want
    assert all(p not in herdr.closed for p in ("wDIV:p-int", "wUSR:p-usr"))
    assert (wt.exists(), sess_f.exists(), restarts) == (True, True, ["apply"])
    assert "restarted fresh oversee waiting on owner instructions" in apply_out
    inbox = handoffs.list_handoffs("oversee", inbox=True)
    assert len(inbox) == 1
    assert "Wait on the owner's instructions" in inbox[0].message
    assert all(p in inbox[0].message for p in want)
    _ = run_cli(["--force"], "force")
    assert restarts == ["apply"]


def test_clean_bounds_remote_timeout_and_batches_remote_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops.commands import COMMAND_TIMEOUT, TIMED_OUT

    seen_timeouts: list[float] = []
    calls: list[list[str]] = []

    def slow_herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        seen_timeouts.append(COMMAND_TIMEOUT.get())
        return CommandResult(TIMED_OUT, "", "timed out")

    bound = clean_remote.RemoteRunner(slow_herdr, "dead-peer")
    assert bound(["pane", "list"]).returncode == TIMED_OUT
    assert bound(["agent", "list"]).returncode == TIMED_OUT
    assert bound.timed_out is True
    assert clean.clean_hold.has_live_work(bound, "w1:p1") is True
    assert len(calls) == 1
    assert seen_timeouts == [8.0]

    ssh_calls: list[tuple[float, Sequence[str]]] = []
    ssh_rc = [0]

    def fake_mk(_prog: str, *, seconds: float = 0.0, **_kw: object) -> clean.Runner:
        def _run(args: Sequence[str]) -> CommandResult:
            ssh_calls.append((seconds, args))
            return CommandResult(ssh_rc[0], "", "")

        return _run

    monkeypatch.setattr(clean_remote, "make_runner", fake_mk)
    cwds = ["/m/off/dispatch-a", "/m/off/dispatch-b"]
    latched: set[str] = set()
    assert remote_dirty("peer", "/m/off", cwds, timed_out=latched) is False
    assert len(ssh_calls) == 1
    assert ssh_calls[0][0] == 8.0
    assert "dispatch-a" in ssh_calls[0][1][-1]
    assert "dispatch-b" in ssh_calls[0][1][-1]
    ssh_rc[0] = TIMED_OUT
    assert remote_dirty("peer", "/m/off", cwds, timed_out=latched) is True
    assert remote_dirty("peer", "/m/off", cwds, timed_out=latched) is True
    assert len(ssh_calls) == 2

    observed_clean_timeout: list[float] = []
    empty_remote = _FakeHerdr(
        panes=[], workspaces=[{"workspace_id": "wU", "label": "user"}]
    )
    remote_calls: list[list[str]] = []

    def mixed_herdr(args: Sequence[str]) -> CommandResult:
        cmd = list(args)
        observed_clean_timeout.append(COMMAND_TIMEOUT.get())
        if cmd[:2] == ["--machine", "empty-peer"]:
            remote_calls.append(cmd[2:])
            return empty_remote(cmd[2:])
        return _FakeHerdr(panes=[], workspaces=[]).__call__(cmd)

    cfg = tmp_path / "cfg" / "agent-practice"
    cfg.mkdir(parents=True)
    _ = (cfg / "host.toml").write_text(
        '[[offload]]\nname = "e"\nherdr_machine = "empty-peer"\n', "utf-8"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    _ = clean.run_clean(
        clean.CleanOptions(dry_run=True),
        now=1000.0,
        runner=mixed_herdr,
        state_dir=tmp_path / "state",
    )
    assert COMMAND_TIMEOUT.get() == float("inf")
    assert all(t <= 10.0 for t in observed_clean_timeout)
    assert remote_calls == [["workspace", "list"]]
