"""Tests for holding dispatched worker panes with unsaved or background work."""

from __future__ import annotations

import argparse
import json
import shutil
from typing import TYPE_CHECKING

import pytest
from _clean_helpers import IDLE_FOOTER as _IDLE_FOOTER
from _clean_helpers import FakeHerdr as _Herdr
from _clean_helpers import configure_divisions, init_repo, pane
from _clean_helpers import git as _git
from _clean_helpers import make_worktree as _worktree
from agent_ops import (
    briefs,
    clean,
    clean_cli,
    clean_hold,
    dirty_report,
    dispatch_worktree_store,
    handoffs,
    merge_holds,
    message_cli,
    message_receipts,
)

if TYPE_CHECKING:
    from pathlib import Path

_SHELL_FOOTER = (
    "\u276f\n  ⏵⏵ bypass permissions on · 1 shell · esc to interrupt · ← 1 agent\n"
)
_TASKS_FOOTER = (
    "\u276f\n  ⏵⏵ bypass permissions on · 2 background tasks · ← 1 agent · ↓ to manage\n\n"
    "  \u25cf main\n  \u25ef general-purpose  Footer probe sleep   2s · ↓ 40.1k tokens\n"
)


@pytest.mark.parametrize(
    ("visible", "busy"),
    [
        (_IDLE_FOOTER, False),
        (_SHELL_FOOTER, True),
        (_TASKS_FOOTER, True),
        ("  ⏵⏵ bypass permissions on · ← 1 agent\n", False),
        ("  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 2 agents\n", False),
        ("  ⏵⏵ bypass permissions on · 0 shells · ← 2 agents\n", False),
        ("  0 shells still running\n\u276f\n", False),
        ("  no shells still running\n\u276f\n", False),
        (
            "  • just test — passed (1216 pytest tests and all 44 shell tests).\n"
            + "─" * 20
            + "\n>\n"
            + "─" * 20
            + "\n? for shortcuts\n",
            False,
        ),
        (
            "  ✻ Sautéed for 59s · done 6:20 AM · 1 shell still running\n"
            "\u276f\n"
            "  ⏵⏵ bypass permissions on · 1 shell · ← 2 agents · ↓ to manage\n",
            True,
        ),
        ("\u276f\n  ⏵⏵ bypass permissions on · 1 monitor · ← 1 agent\n", True),
        ("\u203a \n  1 background terminal running · /ps to view\n", True),
        ("\u25cf Waiting for 1 background agent to finish\n\u276f\n", True),
        ("  2 shells still running\n\u276f\n", True),
        ("I started 1 shell earlier.\n" + "line\n" * 20 + _IDLE_FOOTER, False),
    ],
)
def test_shows_background_work_reads_only_the_footer(visible: str, busy: bool) -> None:
    assert clean_hold.shows_background_work(visible) is busy


def _worker(pid: str, wt: Path, status: str, seq: int = 1) -> dict[str, object]:
    return pane(pid, status, wt, workspace_id="wAO", state_change_seq=seq)


def _agent(pid: str, seq: int = 1) -> dict[str, object]:
    return {"pane_id": pid, "name": f"ao-{pid}", "state_change_seq": seq}


def test_clean_holds_done_workers_with_unsaved_or_background_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    configure_divisions(monkeypatch, tmp_path / "cfg", {"agent-practice": [root]})
    dirty = _worktree(st_dir, root, "d-dirty")
    _ = (dirty / "README.md").write_text("edited\n", "utf-8")
    shell = _worktree(st_dir, root, "d-shell")
    briefed = _worktree(st_dir, root, "d-briefed")
    _ = (briefed / "README.md").write_text("committed\n", "utf-8")
    _ = _git(briefed, "commit", "-q", "-am", "done")
    dirty_briefed = _worktree(st_dir, root, "d-dirty-briefed", status="failed")
    _ = (dirty_briefed / "README.md").write_text("uncommitted\n", "utf-8")
    for title, summary, sev, rid in (
        ("Blocked", "Work remains", "blocker", "d-briefed"),
        ("Done", "Premature brief", "info", "d-dirty-briefed"),
    ):
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", title, summary, sev, run_id=rid)
        )
    merged = _worktree(st_dir, root, "d-merged", status="merged")
    _ = (merged / "README.md").write_text("edited\n", "utf-8")
    rows = (
        ("p-dirty", dirty),
        ("p-shell", shell),
        ("p-merged", merged),
        ("p-briefed", briefed),
        ("p-dirty-briefed", dirty_briefed),
    )
    herdr = _Herdr(
        panes=[_worker(pid, wt, "done") for pid, wt in rows],
        agents=[_agent(pid) for pid, _ in rows],
        visible={"p-shell": _SHELL_FOOTER},
    )
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert res.closed_panes == ("p-briefed",)
    want_held = ("p-dirty", "p-shell", "p-merged", "p-dirty-briefed")
    assert (res.held_panes, res.nudged_panes, herdr.prompts) == (want_held, (), [])
    assert briefed.is_dir()
    assert dispatch_worktree_store.load_worktrees(st_dir)[2].status == "active"
    assert (dirty_briefed / "README.md").read_text("utf-8") == "uncommitted\n"
    assert (merged / "README.md").read_text("utf-8") == "edited\n"
    found = briefs.list_briefs(state_dir=st_dir)
    (dirty_brief,) = [b for b in found if b.title == dirty_report.HANDOFF_TITLE]
    assert (dirty_brief.division, dirty_brief.severity) == ("agent-practice", "blocker")
    assert str(dirty_briefed.resolve()) in dirty_brief.summary
    assert handoffs.read_handoffs(st_dir / "handoffs/agent-practice.json") == []


def test_clean_prompts_a_held_dirty_worker_once_after_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-slow")
    _ = (wt / "README.md").write_text("edited\n", "utf-8")
    pane, agent = _worker("p-slow", wt, "idle", 5), _agent("p-slow", 5)
    herdr = _Herdr(panes=[pane], agents=[agent])

    def sweep(ts: float, *, dry_run: bool = False) -> clean.CleanResult:
        opts = clean.CleanOptions(dry_run=dry_run)
        return clean.run_clean(opts, now=ts, runner=herdr, state_dir=st_dir)

    first = sweep(1000.0)
    assert (first.closed_panes, first.held_panes) == ((), ())
    h = sweep(1000.0 + 15 * 60)
    assert (h.closed_panes, h.held_panes, h.nudged_panes) == ((), ("p-slow",), ())
    assert sweep(1000.0 + 31 * 60, dry_run=True).nudged_panes == ()
    _ = message_cli.handoff
    n = sweep(1000.0 + 31 * 60)
    (r,) = message_receipts.list_receipts(root=st_dir)
    assert (n.closed_panes, n.nudged_panes) == ((), ("p-slow",))
    assert (r.target, r.delivery_mode, herdr.prompts) == ("p-slow", "idle-only", [])
    assert (r.body.startswith("agent-ops clean"), str(wt) in r.body) == (True, True)
    assert not handoffs.list_handoffs("dispatch:d-slow", inbox=True)

    pane["agent_status"] = "working"
    assert sweep(1000.0 + 34 * 60).held_panes == ()
    pane["agent_status"], pane["state_change_seq"] = "idle", 9
    agent["state_change_seq"] = 9
    _ = sweep(1000.0 + 40 * 60)
    l8r = sweep(1000.0 + 90 * 60)
    assert (l8r.held_panes, l8r.nudged_panes, herdr.prompts) == (("p-slow",), (), [])

    _ = _git(wt, "commit", "-q", "-am", "work")
    assert sweep(1000.0 + 91 * 60).held_panes == ("p-slow",)
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Gate passed", "Done", "info", run_id="d-slow"
        )
    )
    assert sweep(1000.0 + 92 * 60).held_lines == ("skipped p-slow (active dispatch)",)
    herdr.panes.clear()
    _ = sweep(1000.0 + 93 * 60)
    assert clean_hold.load_nudged(st_dir) == {}


def test_clean_nudges_edits_after_a_commit_and_explicit_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "default-state"))
    for did, commit in (("d-edit", True), ("d-explicit", False)):
        state = tmp_path / did
        wt = _worktree(state, tmp_path / f"repo-{did}", did)
        if commit:
            _ = _git(wt, "commit", "-q", "--allow-empty", "-m", "work")
        _ = (wt / "new.txt").write_text("unfinished\n")
        pane = _worker(f"p-{did}", wt, "done") | {"idle_since": 10.0}
        res = clean.run_clean(now=2000.0, runner=_Herdr([pane], []), state_dir=state)
        assert res.nudged_panes == (f"p-{did}",)
        (rec,) = message_receipts.list_receipts(root=state)
        assert (rec.target, rec.delivery_mode) == (f"p-{did}", "idle-only")
    assert not (tmp_path / "default-state" / "agent-ops" / "messages").exists()
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    grace = [parser.parse_args(a).nudge_grace for a in ([], ["--nudge-grace", "1h"])]
    assert grace == ["30m", "1h"]


@pytest.mark.parametrize("legacy_notice", [False, True])
def test_clean_holds_done_build_with_hidden_background_work_until_manual_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, legacy_notice: bool
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-running")
    _ = (wt / "README.md").write_text("committed while gate runs\n", "utf-8")
    _ = _git(wt, "commit", "-q", "-am", "work")
    herdr = _Herdr(panes=[_worker("p-running", wt, "done")], agents=[])
    if legacy_notice:
        msg = (
            "Worker d-running stopped without filing a manual brief; inspect its pane."
        )
        title = "Dispatched worker stopped (d-running)"
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", title, msg, "info", run_id="d-running")
        )
    else:
        env = {
            "AGENT_OPS_DISPATCH_ID": "d-running",
            "AGENT_OPS_DIVISION": "agent-practice",
        }
        notice = briefs.auto_brief_on_stop(env)
        assert notice is not None
        assert "ended a turn" in notice.title
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, res.held_panes) == ((), ("p-running",))

    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Gate passed", "Done", "info", run_id="d-running"
        )
    )
    res = clean.run_clean(now=1001.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, res.held_panes) == (("p-running",), ())
    assert wt.is_dir()
    assert dispatch_worktree_store.load_worktrees(st_dir)[0].status == "active"


def test_clean_holds_live_run_worktree_until_run_ends(tmp_path: Path) -> None:
    state = tmp_path / "state"
    root = tmp_path / "repo/.worktrees/run-r-test-build"
    root.mkdir(parents=True)
    run = state / "runs/r-test/run.json"
    run.parent.mkdir(parents=True)
    _ = run.write_text('{"status":"running"}')
    herdr = _Herdr([_worker("p-build", root, "done")], [])

    assert clean.run_clean(runner=herdr, state_dir=state).held_panes == ("p-build",)
    assert herdr.closed == []
    _ = run.write_text('{"status":"ended"}')
    assert clean.run_clean(runner=herdr, state_dir=state).closed_panes == ("p-build",)


def _real_dispatch(
    st_dir: Path, root: Path, did: str, status: dispatch_worktree_store.WorktreeStatus
) -> Path:
    if not root.exists():
        init_repo(root, "README.md", "master")
    wt, branch = root / ".worktrees" / f"dispatch-{did}", f"dispatch/{did}"
    base = _git(root, "rev-parse", "HEAD")
    _ = _git(root, "worktree", "add", "-q", "-b", branch, str(wt))
    _ = (wt / f"{did}.txt").write_text("work\n", "utf-8")
    _ = (_git(wt, "add", "."), _git(wt, "commit", "-q", "-m", did))
    fields = (did, "agent-practice", str(root), str(wt), branch, base, f"ao-{did}")
    rec = dispatch_worktree_store.DispatchWorktree(*fields, 1.0, status)
    dispatch_worktree_store.upsert_record(rec, st_dir)
    return wt


_WAITS: tuple[
    tuple[str, dispatch_worktree_store.WorktreeStatus, briefs.Severity, str], ...
] = (
    ("d-gate-fail", "active", "blocker", "gate: fail pending Sprawl grants"),
    ("d-conflict", "conflict", "blocker", "Merge conflict in dispatch d-conflict"),
    ("d-gate-pass", "active", "info", "gate: pass"),
)


def _waiting_fleet(tmp_path: Path) -> tuple[Path, Path, _Herdr]:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    for did, status, sev, title in _WAITS:
        wt = _real_dispatch(st_dir, root, did, status)
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", title, title, sev, run_id=did),
            state_dir=st_dir,
        )
        assert _git(wt, "status", "--porcelain") == ""
    worktrees = root / ".worktrees"
    rows = [
        _worker(f"p-{d}", worktrees / f"dispatch-{d}", "idle") | {"idle_since": 10.0}
        for d, *_ in _WAITS
    ]
    return st_dir, root, _Herdr(panes=rows, agents=[])


def test_clean_keeps_workers_waiting_on_the_lead_then_reports_the_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    st_dir, _root, herdr = _waiting_fleet(tmp_path)
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, herdr.closed) == ((), [])
    ids = {b.run_id: b.id for b in briefs.list_briefs(state_dir=st_dir)}
    assert res.held_lines == (
        f"skipped p-d-gate-fail (waiting on lead: open brief {ids['d-gate-fail']})",
        f"skipped p-d-conflict (waiting on lead: open brief {ids['d-conflict']})",
        "skipped p-d-gate-pass (waiting on merge: unmerged commits on dispatch/d-gate-pass)",
    )
    res = clean.run_clean(now=1000.0 + 86400, runner=herdr, state_dir=st_dir)
    assert herdr.closed == ["p-d-conflict"]
    assert all("held past the 24h limit" in line for line in res.closure_lines)
    prefix = "clean: closed waiting worker pane "
    reports = [b for b in briefs.list_briefs(state_dir=st_dir) if prefix in b.title]
    assert sorted(b.title.removeprefix(prefix) for b in reports) == sorted(herdr.closed)
    assert {(b.division, b.severity, b.run_id) for b in reports} == {
        ("agent-practice", "info", "")
    }


def test_clean_keeps_active_workers_after_the_wait_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    st_dir, root, herdr = _waiting_fleet(tmp_path)
    ids = {b.run_id: b.id for b in briefs.list_briefs(state_dir=st_dir)}
    _ = briefs.resolve_brief(ids["d-gate-fail"], state_dir=st_dir)
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert res.held_panes == tuple(f"p-{d}" for d, *_ in _WAITS)
    assert "waiting on merge: unmerged commits" in res.held_lines[0]

    _ = _git(root, "merge", "-q", "--no-edit", "dispatch/d-gate-fail")
    hold = merge_holds.new_hold("d-gate-pass", "variant dropped; never merge", "lead")
    _ = merge_holds.add_hold(hold, state_dir=st_dir)
    res = clean.run_clean(now=1001.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, res.held_panes) == (
        ("p-d-gate-fail",),
        ("p-d-conflict", "p-d-gate-pass"),
    )
    assert all("held past" not in line for line in res.closure_lines)


def test_clean_unblocks_deleted_and_zero_commit_active_panes_with_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    wt_del = _real_dispatch(st_dir, root, "d-del", "active")
    wt_stale = _real_dispatch(st_dir, root, "d-stale", "merged")
    wt_zero = _real_dispatch(st_dir, root, "d-zero", "active")
    _ = _git(root, "merge", "-q", "--no-edit", "dispatch/d-zero")
    _ = (wt_zero / "dirty.txt").write_text("unsaved\n", "utf-8")
    b = briefs.BriefInput("agent-practice", "Done", "ok", "info", run_id="d-zero")
    _ = briefs.add_brief(b, state_dir=st_dir)
    shutil.rmtree(wt_del)
    proc = {"pid": 3, "name": "pytest", "argv": ["pytest"]}
    child = {
        "shell_pid": 1,
        "foreground_process_group_id": 2,
        "foreground_processes": [proc],
    }
    specs = (("p-del", wt_del), ("p-stale", wt_stale), ("p-zero", wt_zero))
    herdr = _Herdr(
        panes=[_worker(p, w, "done") for p, w in specs], proc_info={"p-del": child}
    )
    first = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert first.closed_panes == ()
    assert first.held_lines == (
        "skipped p-del (live background task or child process)",
        "skipped p-zero (uncommitted worktree changes)",
        "skipped p-stale (dispatch merge not verified)",
    )
    assert wt_stale.is_dir()
    herdr.panes = [p for p in herdr.panes if p["pane_id"] != "p-stale"]
    herdr.proc_info.clear()
    second = clean.run_clean(now=1001.0, runner=herdr, state_dir=st_dir)
    assert (second.closed_panes, second.held_lines) == (
        ("p-del",),
        ("skipped p-zero (uncommitted worktree changes)",),
    )
    assert _git(root, "rev-parse", "--verify", "refs/heads/dispatch/d-del")
    herdr.panes = [p for p in herdr.panes if p["pane_id"] != "p-del"]
    (wt_zero / "dirty.txt").unlink()
    third = clean.run_clean(now=1002.0, runner=herdr, state_dir=st_dir)
    assert (third.closed_panes, third.held_panes) == (("p-zero",), ())


def test_clean_closes_clean_finished_waiting_panes_and_holds_dirty_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    wt_merge = _real_dispatch(st_dir, root, "d-merge", "active")
    wt_lead = _real_dispatch(st_dir, root, "d-lead", "conflict")
    wt_stop = _real_dispatch(st_dir, root, "d-stop", "active")
    wt_zero = root / ".worktrees" / "dispatch-d-zero-wait"
    _ = _git(root, "worktree", "add", "-q", "-b", "dispatch/d-zero-wait", str(wt_zero))
    z_rec = dispatch_worktree_store.DispatchWorktree(
        "d-zero-wait",
        "agent-practice",
        str(root),
        str(wt_zero),
        "dispatch/d-zero-wait",
        _git(root, "rev-parse", "HEAD"),
        "ao-d-zero-wait",
        1.0,
        "active",
    )
    dispatch_worktree_store.upsert_record(z_rec, st_dir)
    wt_dirty = _real_dispatch(st_dir, root, "d-dirty-wait", "active")
    wt_sdirty = _real_dispatch(st_dir, root, "d-stop-dirty", "active")
    wt_idle = _real_dispatch(st_dir, root, "d-idle-wait", "active")
    wt_work = _real_dispatch(st_dir, root, "d-working", "active")
    for wt in (wt_dirty, wt_sdirty):
        _ = (wt / "wip.txt").write_text("unsaved\n", "utf-8")
    for did, sev in (
        ("d-merge", "info"),
        ("d-lead", "blocker"),
        ("d-stop", "decision"),
        ("d-zero-wait", "decision"),
        ("d-dirty-wait", "blocker"),
        ("d-stop-dirty", "info"),
        ("d-idle-wait", "info"),
    ):
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", "Title", "Body", sev, run_id=did),
            state_dir=st_dir,
        )
    herdr = _Herdr(
        panes=[
            _worker("p-merge", wt_merge, "done"),
            _worker("p-lead", wt_lead, "exited"),
            _worker("p-stop", wt_stop, "stopped"),
            _worker("p-zero", wt_zero, "done"),
            _worker("p-dirty", wt_dirty, "done"),
            _worker("p-sdirty", wt_sdirty, "stopped"),
            _worker("p-idle", wt_idle, "idle") | {"idle_since": 10.0},
            _worker("p-work", wt_work, "working"),
        ]
    )
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert res.closed_panes == ("p-merge", "p-lead", "p-stop", "p-zero")
    assert res.held_lines == (
        "skipped p-dirty (uncommitted worktree changes)",
        "skipped p-sdirty (uncommitted worktree changes)",
        "skipped p-idle (waiting on merge: unmerged commits on dispatch/d-idle-wait)",
    )
    for wt, did in (
        (wt_merge, "d-merge"),
        (wt_lead, "d-lead"),
        (wt_stop, "d-stop"),
        (wt_zero, "d-zero-wait"),
    ):
        assert wt.is_dir()
        assert _git(root, "rev-parse", "--verify", f"refs/heads/dispatch/{did}")
    statuses = {
        r.dispatch_id: r.status for r in dispatch_worktree_store.load_worktrees(st_dir)
    }
    assert (
        statuses["d-merge"],
        statuses["d-lead"],
        statuses["d-stop"],
        statuses["d-zero-wait"],
    ) == (
        "active",
        "conflict",
        "active",
        "active",
    )


def _unit_spec(
    uid: str, status: str = "done", mode: str = "build"
) -> dict[str, object]:
    check = ["just", "lint"] if mode == "review" else ["just", "test"]
    return {"id": uid, "status": status, "mode": mode, "check": check}


def _append_ledger(store: Path, entry: dict[str, object]) -> None:
    with (store / "ledger.jsonl").open("a", encoding="utf-8") as fh:
        _ = fh.write(json.dumps(entry) + "\n")


def _setup_live_run(
    tmp_path: Path, run_id: str, unit_specs: list[dict[str, object]]
) -> tuple[Path, Path, Path, Path]:
    state, repo = tmp_path / "state", tmp_path / "repo"
    init_repo(repo, "README.md", "master")
    integ_wt = repo / ".worktrees" / f"run-{run_id}-integration"
    _ = _git(
        repo, "worktree", "add", "-q", "-b", f"run/{run_id}/integration", str(integ_wt)
    )
    run_dir = state / "runs" / run_id
    run_dir.mkdir(parents=True)
    run_body = {"id": run_id, "status": "running", "units_repo": str(repo)}
    _ = (run_dir / "run.json").write_text(json.dumps(run_body), encoding="utf-8")
    app = {"plan_sha": "sha-plan-1", "units": {"run": run_id, "units": unit_specs}}
    _ = (run_dir / "approval.json").write_text(json.dumps(app), encoding="utf-8")
    store = repo / ".git" / "agent-ops" / run_id
    store.mkdir(parents=True)
    _ = (store / "units.json").write_text(
        json.dumps({"run": run_id, "units": unit_specs}), encoding="utf-8"
    )
    return state, repo, integ_wt, store


def _add_run_unit_wt(
    repo: Path, run_id: str, unit_id: str, *, commit_text: str = ""
) -> Path:
    wt = repo / ".worktrees" / f"run-{run_id}-{unit_id}"
    branch = f"run/{run_id}/{unit_id}"
    _ = _git(
        repo,
        "worktree",
        "add",
        "-q",
        "-b",
        branch,
        str(wt),
        f"run/{run_id}/integration",
    )
    if commit_text:
        _ = (wt / f"{unit_id}.txt").write_text(commit_text, encoding="utf-8")
        _ = (_git(wt, "add", "."), _git(wt, "commit", "-q", "-m", unit_id))
    return wt


def _merge_run_unit(integ_wt: Path, store: Path, run_id: str, unit_id: str) -> str:
    _ = _git(integ_wt, "merge", "-q", "--no-ff", "--no-edit", f"run/{run_id}/{unit_id}")
    sha = _git(integ_wt, "rev-parse", "HEAD")
    _append_ledger(
        store, {"time": 100.0, "kind": "merged", "unit": unit_id, "commit": sha}
    )
    return sha


def test_clean_closes_clean_finished_run_units_and_holds_unsafe_ones(
    tmp_path: Path,
) -> None:
    rid = "r-20261215-0100-aaaa"
    rows = (
        ("u-done", "done", "build", "done\n"),
        ("u-exited", "done", "build", "exited\n"),
        ("u-stopped", "done", "build", "stopped\n"),
        ("u-review", "done", "review", ""),
        ("u-ext", "todo", "build", "ext\n"),
        ("u-unmerged", "done", "build", "unmerged\n"),
        ("u-blocked", "blocked", "build", "blocked\n"),
        ("u-failed", "failed", "build", "failed\n"),
        ("u-blk-dirty", "blocked", "build", "blocked\n"),
        ("u-dirty", "done", "build", "dirty\n"),
        ("u-rev-dirty", "done", "review", ""),
        ("u-active", "claimed", "build", ""),
        ("u-active-stop", "claimed", "build", ""),
        ("u-idle", "done", "build", "idle\n"),
    )
    specs = [_unit_spec(u, st, m) for u, st, m, _ in rows]
    state, repo, integ_wt, store = _setup_live_run(tmp_path, rid, specs)
    wts = {u: _add_run_unit_wt(repo, rid, u, commit_text=b) for u, _, _, b in rows}
    for uid in ("u-done", "u-exited", "u-stopped", "u-dirty"):
        _ = _merge_run_unit(integ_wt, store, rid, uid)
    _ = _git(repo, "merge", "-q", "--no-ff", "--no-edit", f"run/{rid}/u-ext")
    _append_ledger(
        store,
        {
            "time": 110.0,
            "kind": "merged",
            "unit": "u-ext",
            "commit": _git(repo, "rev-parse", "HEAD"),
            "target_ref": "refs/heads/master",
            "plan_sha": "sha-plan-1",
        },
    )
    (wts["u-done"] / "sub").mkdir()
    for uid, fn in (
        ("u-blk-dirty", "wip.txt"),
        ("u-dirty", "scratch.txt"),
        ("u-rev-dirty", "notes.txt"),
    ):
        _ = (wts[uid] / fn).write_text("unsaved\n", encoding="utf-8")
    child_proc = {
        "shell_pid": 1,
        "foreground_process_group_id": 2,
        "foreground_processes": [{"pid": 9, "name": "pytest", "argv": ["pytest"]}],
    }
    herdr = _Herdr(
        panes=[
            _worker("p-done", wts["u-done"] / "sub", "done"),
            _worker("p-exited", wts["u-exited"], "exited"),
            _worker("p-stopped", wts["u-stopped"], "stopped"),
            _worker("p-review", wts["u-review"], "done"),
            _worker("p-ext", wts["u-ext"], "done"),
            _worker("p-unmerged", wts["u-unmerged"], "done"),
            _worker("p-blocked", wts["u-blocked"], "exited"),
            _worker("p-failed", wts["u-failed"], "stopped"),
            _worker("p-working", wts["u-done"], "working"),
            _worker("p-child", wts["u-done"], "done"),
            _worker("p-blk-dirty", wts["u-blk-dirty"], "done"),
            _worker("p-dirty", wts["u-dirty"], "done"),
            _worker("p-rev-dirty", wts["u-rev-dirty"], "done"),
            _worker("p-active", wts["u-active"], "done"),
            _worker("p-active-stop", wts["u-active-stop"], "stopped"),
            _worker("p-idle", wts["u-idle"], "idle") | {"idle_since": 10.0},
            _worker("p-integ", integ_wt, "done"),
        ],
        proc_info={"p-child": child_proc},
    )
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=state)
    assert res.closed_panes == (
        "p-done",
        "p-exited",
        "p-stopped",
        "p-review",
        "p-ext",
        "p-unmerged",
        "p-blocked",
        "p-failed",
    )
    assert res.held_lines == (
        "skipped p-child (live background task or child process)",
        "skipped p-blk-dirty (uncommitted worktree changes)",
        "skipped p-dirty (uncommitted worktree changes)",
        "skipped p-rev-dirty (uncommitted worktree changes)",
        "skipped p-active (live run worktree)",
        "skipped p-active-stop (live run worktree)",
        "skipped p-idle (live run worktree)",
        "skipped p-integ (live run worktree)",
    )
    assert wts["u-blocked"].is_dir()
    assert wts["u-unmerged"].is_dir()
    assert _git(repo, "rev-parse", "--verify", f"refs/heads/run/{rid}/u-blocked")


def test_clean_closes_superseded_respawn_panes_and_keeps_current_ones(
    tmp_path: Path,
) -> None:
    rid = "r-20261215-0101-bbbb"
    uids = ("u-work", "u-idle", "u-old-idle", "u-shell", "u-dup", "u-seq", "u-orphan")
    specs = [_unit_spec(u, "claimed") for u in uids]
    state, repo, _integ_wt, store = _setup_live_run(tmp_path, rid, specs)
    wts = {u: _add_run_unit_wt(repo, rid, u, commit_text="w\n") for u in uids}
    _ = (wts["u-work"] / "wip.txt").write_text("dirty\n", encoding="utf-8")
    for uid, pid in (
        ("u-work", "p-w1"),
        ("u-work", "p-w-live"),
        ("u-old-idle", "p-oi-cur"),
        ("u-dup", "p-d1"),
        ("u-dup", "p-d-cur"),
        ("u-orphan", "p-o1"),
        ("u-orphan", "p-o-gone"),
    ):
        _append_ledger(
            store, {"time": 100.0, "kind": "spawn", "unit": uid, "pane": pid}
        )
    herdr = _Herdr(
        panes=[
            _worker("p-w1", wts["u-work"], "done", seq=10),
            _worker("p-w2", wts["u-work"], "exited", seq=20),
            _worker("p-w-live", wts["u-work"], "working", seq=30),
            _worker("p-i1", wts["u-idle"], "stopped", seq=10),
            _worker("p-i-cur", wts["u-idle"], "idle", seq=20) | {"idle_since": 10.0},
            _worker("p-oi-old", wts["u-old-idle"], "idle", seq=10)
            | {"idle_since": 10.0},
            _worker("p-oi-cur", wts["u-old-idle"], "done", seq=20),
            _worker("p-sh", wts["u-shell"], "unknown", seq=99),
            _worker("p-sh-cur", wts["u-shell"], "done", seq=10),
            _worker("p-d1", wts["u-dup"], "done", seq=100),
            _worker("p-d-cur", wts["u-dup"], "done", seq=200),
            _worker("p-s-old", wts["u-seq"], "done", seq=10),
            _worker("p-s-cur", wts["u-seq"], "done", seq=25),
            _worker("p-o1", wts["u-orphan"], "done", seq=50),
        ]
    )
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=state)
    assert res.closed_panes == ("p-i1", "p-d1", "p-s-old", "p-o1")
    assert res.held_lines == (
        "skipped p-i-cur (live run worktree)",
        "skipped p-oi-old (live run worktree)",
        "skipped p-oi-cur (live run worktree)",
        "skipped p-sh-cur (live run worktree)",
        "skipped p-d-cur (live run worktree)",
        "skipped p-s-cur (live run worktree)",
        "skipped p-w1 (uncommitted worktree changes)",
        "skipped p-w2 (uncommitted worktree changes)",
    )
    assert res.dirty_lines == ()
    assert (wts["u-work"] / "wip.txt").read_text(encoding="utf-8") == "dirty\n"

    (store / "units.json").unlink()
    single = _Herdr(panes=[_worker("p-d-cur", wts["u-dup"], "done", seq=200)])
    assert clean.run_clean(now=1002.0, runner=single, state_dir=state).held_lines == (
        "skipped p-d-cur (live run worktree)",
    )
    forced = clean.run_clean(
        clean.CleanOptions(force=True), now=1005.0, runner=single, state_dir=state
    )
    assert forced.closed_panes == ("p-d-cur",)


def _receipts(st_dir: Path) -> dict[str, briefs.Brief]:
    found = briefs.list_briefs(state_dir=st_dir)
    pfx = "clean: no completion receipt"
    return {b.run_id: b for b in found if b.title.startswith(pfx)}


def test_clean_files_a_synthetic_receipt_for_quiet_unbriefed_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    configure_divisions(monkeypatch, tmp_path / "cfg", {"agent-practice": [root]})
    wts = {d: _worktree(st_dir, root, d) for d in ("d-quiet", "d-done", "d-busy")}
    quiet = wts["d-quiet"]
    _ = (quiet / "README.md").write_text("staged\n", "utf-8")
    _ = _git(quiet, "add", "README.md")
    _ = (quiet / "README.md").write_text("worktree\n", "utf-8")
    _ = (quiet / "new.txt").write_text("untracked\n", "utf-8")
    status = _git(quiet, "status", "--porcelain")
    rows = (("p-quiet", "d-quiet", "idle"), ("p-done", "d-done", "done"))
    rows += (("p-busy", "d-busy", "idle"),)
    herdr = _Herdr(
        panes=[_worker(p, wts[d], s) for p, d, s in rows],
        agents=[_agent(p) for p, _, _ in rows],
        fail_close={"p-done"},
    )

    def sweep(minutes: int, *, dry_run: bool = False) -> clean.CleanResult:
        opts = clean.CleanOptions(dry_run=dry_run)
        ts = 1000.0 + minutes * 60
        return clean.run_clean(opts, now=ts, runner=herdr, state_dir=st_dir)

    _ = sweep(0)
    early = sweep(100)
    assert (early.closed_panes, len(early.held_panes)) == ((), 3)
    herdr.agents[2]["state_change_seq"] = 7
    _ = sweep(101)
    preview = sweep(121, dry_run=True)
    assert preview.closed_panes == ("p-done",)
    assert "p-quiet" in preview.held_panes
    assert (_receipts(st_dir), _git(quiet, "for-each-ref", "refs/archive")) == ({}, "")

    res = sweep(121)
    assert not res.closed_panes
    assert "p-quiet" in res.held_panes
    assert any("p-done" in e for e in res.skipped_errors)
    assert "p-busy" in res.held_panes
    got = _receipts(st_dir)
    assert (list(got), got["d-quiet"].severity) == (["d-quiet"], "blocker")
    assert "kept open" in got["d-quiet"].summary
    pfx = "refs/archive/dispatch/d-quiet"
    assert f"{pfx}/index" in got["d-quiet"].summary
    assert _git(quiet, "show", f"{pfx}/index:README.md") == "staged"
    assert _git(quiet, "ls-tree", "--name-only", f"{pfx}/index") == "README.md"
    assert _git(quiet, "show", f"{pfx}/wip:README.md") == "worktree"
    assert _git(quiet, "show", f"{pfx}/wip:new.txt") == "untracked"
    assert _git(quiet, "status", "--porcelain") == status
    assert _git(quiet, "diff", "--cached", "--name-only") == "README.md"

    herdr.fail_close.clear()
    late = sweep(122)
    assert late.closed_panes == ("p-done",)
    assert "no uncommitted work" in _receipts(st_dir)["d-done"].summary
    assert _git(wts["d-done"], "for-each-ref", f"{pfx[:-8]}/d-done") == ""
    assert "d-busy" not in _receipts(st_dir)
    assert "p-busy" in sweep(222).closed_panes
    assert _receipts(st_dir)["d-busy"].severity == "blocker"


def test_verified_merge_needs_readable_process_evidence(tmp_path: Path) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    wt = _real_dispatch(state, repo, "d-landed", "merged")
    _ = _git(repo, "merge", "-q", "--no-edit", "dispatch/d-landed")
    herdr = _Herdr(panes=[_worker("p-landed", wt, "done")])
    blocked = clean.run_clean(now=1000, runner=herdr, state_dir=state)
    assert blocked.held_lines == (
        "skipped p-landed (cannot verify merged pane is idle)",
    )
    assert not herdr.closed
    herdr.proc_info["p-landed"] = {"shell_pid": 1, "foreground_processes": []}
    verified = clean.run_clean(now=1001, runner=herdr, state_dir=state)
    assert verified.closed_panes == ("p-landed",)


def test_deleted_merged_worktree_still_checks_branch(tmp_path: Path) -> None:
    state, repo = tmp_path / "state", tmp_path / "repo"
    wt = _real_dispatch(state, repo, "d-stale", "merged")
    _ = _git(repo, "worktree", "remove", str(wt))
    herdr = _Herdr(
        panes=[_worker("p-stale", wt, "done")],
        proc_info={"p-stale": {"shell_pid": 1, "foreground_processes": []}},
    )
    blocked = clean.run_clean(now=1000, runner=herdr, state_dir=state)
    assert blocked.held_lines == ("skipped p-stale (dispatch merge not verified)",)
    assert not herdr.closed
    _ = _git(repo, "merge", "-q", "--no-edit", "dispatch/d-stale")
    assert clean.run_clean(now=1001, runner=herdr, state_dir=state).closed_panes == (
        "p-stale",
    )
