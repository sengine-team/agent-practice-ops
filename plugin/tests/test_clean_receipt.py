"""Tests for receipt-based ``agent-ops clean``, live child detection, and ``--force``."""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

from _clean_helpers import FakeHerdr as _Herdr
from _clean_helpers import git as _git
from _clean_helpers import init_repo as _init_repo
from _clean_helpers import make_worktree as _worktree
from agent_ops import briefs, clean, clean_cli, clean_receipt, dirty_report, handoffs

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest
    from agent_ops.commands import CommandResult


def _write_launch(
    st_dir: Path, did: str, pane: str, agent: str, mode: str = "investigate"
) -> None:
    folder = st_dir / "dispatches"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "dispatch_id": did,
        "division": "agent-practice",
        "repo": "/tmp/repo",
        "mode": mode,
        "agent": agent,
        "agent_kind": "agy",
        "model": "gemini-4-neon-high",
        "pane": pane,
    }
    _ = (folder / f"{did}.json").write_text(json.dumps(payload), "utf-8")


def _proc(pid: int, name: str, argv: list[str] | None = None) -> dict[str, object]:
    if argv is None:
        return {"pid": pid, "name": name}
    return {"pid": pid, "name": name, "argv": argv, "cmdline": " ".join(argv)}


def _pane(
    pid: str, *, status: str = "done", cwd: str = "", focused: bool = False
) -> dict[str, object]:
    base: dict[str, object] = {
        "workspace_id": "wAO",
        "pane_id": pid,
        "agent_status": status,
        "focused": focused,
    }
    return base | ({"cwd": cwd} if cwd else {})


def test_clean_holds_non_worktree_dispatch_on_transient_done_until_manual_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir = tmp_path / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    _write_launch(
        st_dir, "d-agy-1", "wAO:p-agy", "ao-investigate-1", mode="investigate"
    )
    herdr = _Herdr(
        panes=[_pane("wAO:p-agy", status="done")],
        agents=[{"pane_id": "wAO:p-agy", "name": "ao-investigate-1"}],
    )

    first = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert first.closed_panes == ()
    assert first.held_panes == ("wAO:p-agy",)
    assert first.held_lines == ("skipped wAO:p-agy (missing completion receipt)",)

    _ = briefs.auto_brief_on_stop(
        {"AGENT_OPS_DISPATCH_ID": "d-agy-1", "AGENT_OPS_DIVISION": "agent-practice"}
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "Need decision",
            "Choice A or B",
            "decision",
            run_id="d-agy-1",
        )
    )
    second = clean.run_clean(
        clean.CleanOptions(), now=1010.0, runner=herdr, state_dir=st_dir
    )
    assert second.closed_panes == ()
    assert second.held_panes == ("wAO:p-agy",)

    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Investigation done", "Summary", "info", run_id="d-agy-1"
        )
    )
    third = clean.run_clean(
        clean.CleanOptions(), now=1020.0, runner=herdr, state_dir=st_dir
    )
    assert third.closed_panes == ("wAO:p-agy",)
    assert third.held_panes == ()


def test_clean_holds_active_worktree_with_only_decision_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-dec")
    _ = (wt / "README.md").write_text("committed\n", "utf-8")
    _ = _git(wt, "commit", "-q", "-am", "done")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Charter", "Added", "decision", run_id="d-dec"
        )
    )
    herdr = _Herdr(
        panes=[_pane("wAO:p-dec", status="done", cwd=str(wt))],
        agents=[{"pane_id": "wAO:p-dec", "name": "ao-d-dec"}],
    )
    held = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert (held.closed_panes, held.held_lines) == (
        (),
        ("skipped wAO:p-dec (missing completion receipt)",),
    )
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "CI passed", "All green", "info", run_id="d-dec"
        )
    )
    assert clean.run_clean(
        clean.CleanOptions(), now=1005.0, runner=herdr, state_dir=st_dir
    ).closed_panes == ("wAO:p-dec",)


def test_clean_holds_pane_with_live_child_process_and_ignores_mcp_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-proc")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "CI passed", "Done", "info", run_id="d-proc"
        )
    )
    mcp_only = {
        "shell_pid": 100,
        "foreground_process_group_id": 200,
        "foreground_processes": [
            _proc(200, "agy", ["agy"]),
            _proc(
                201,
                "bash",
                [
                    "bash",
                    "/home/ntw/.local/bin/docgraph-host",
                    "agent-practice-docs",
                    "mcp",
                ],
            ),
            _proc(202, "bwrap", ["/usr/bin/bwrap", "agent-practice-docs", "mcp"]),
        ],
    }
    with_pytest = {
        **mcp_only,
        "foreground_processes": [
            *mcp_only["foreground_processes"],
            _proc(203, "pytest", ["pytest", "-q"]),
        ],
    }
    herdr = _Herdr(
        panes=[_pane("wAO:p-proc", status="done", cwd=str(wt))],
        agents=[{"pane_id": "wAO:p-proc", "name": "ao-d-proc"}],
        proc_info={"wAO:p-proc": with_pytest},
    )

    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-proc") is True
    held = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert held.closed_panes == ()
    assert held.held_lines == (
        "skipped wAO:p-proc (live background task or child process)",
    )

    herdr.proc_info["wAO:p-proc"] = mcp_only
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-proc") is False
    closed = clean.run_clean(
        clean.CleanOptions(), now=1005.0, runner=herdr, state_dir=st_dir
    )
    assert closed.closed_panes == ("wAO:p-proc",)


def test_clean_force_bypasses_receipt_and_dirty_holds_but_keeps_focused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    dirty = _worktree(st_dir, root, "d-force")
    _ = (dirty / "README.md").write_text("unsaved\n", "utf-8")
    focused_wt = _worktree(st_dir, root, "d-focus")
    herdr = _Herdr(
        panes=[
            _pane("wAO:p-force", status="done", cwd=str(dirty)),
            _pane("wAO:p-focus", status="done", cwd=str(focused_wt), focused=True),
        ],
        agents=[
            {"pane_id": "wAO:p-force", "name": "ao-d-force"},
            {"pane_id": "wAO:p-focus", "name": "ao-d-focus"},
        ],
    )

    normal = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert normal.closed_panes == ()
    assert normal.held_lines == ("skipped wAO:p-force (missing completion receipt)",)

    forced = clean.run_clean(
        clean.CleanOptions(force=True), now=1005.0, runner=herdr, state_dir=st_dir
    )
    assert forced.closed_panes == ("wAO:p-force",)
    assert forced.closure_lines == ("closed wAO:p-force (forced: agent status done)",)
    assert (dirty / "README.md").read_text("utf-8") == "unsaved\n"
    assert len(handoffs.read_handoffs(st_dir / "handoffs/agent-practice.json")) == 1


def test_clean_cli_reports_skipped_reasons_and_accepts_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for var in (
        "AGENT_RUNS_UNIT",
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_MODE",
    ):
        monkeypatch.delenv(var, raising=False)
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    assert parser.parse_args([]).force is False
    assert parser.parse_args(["--force"]).force is True

    fake_res = clean.CleanResult(
        closed_panes=(),
        pruned_sessions=(),
        held_panes=("wAO:p1", "wAO:p2"),
        held_lines=(
            "skipped wAO:p1 (missing completion receipt)",
            "skipped wAO:p2 (live run worktree)",
        ),
        dirty_lines=("reported 1 dirty cwd(s) in b-1 (division sys, oversee queued)",),
    )
    monkeypatch.setattr(clean, "run_clean", lambda _opts: fake_res)
    rc = clean_cli.cmd_clean_args(parser.parse_args(["--dry-run"]))
    out = capsys.readouterr().out
    assert rc == 0
    assert "skipped 2 pane(s)" in out
    assert "clean: skipped wAO:p1 (missing completion receipt)" in out
    assert "clean: reported 1 dirty cwd(s) in b-1 (division sys, oversee queued)" in out


def test_clean_ignores_agent_mcp_helpers_and_zombies_but_holds_real_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt_done = _worktree(st_dir, root, "d-done-mcp")
    wt_dirty = _worktree(st_dir, root, "d-dirty-mcp")
    _ = (wt_dirty / "README.md").write_text("dirty\n", "utf-8")
    for did in ("d-done-mcp", "d-dirty-mcp"):
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", "CI passed", "Done", "info", run_id=did)
        )
    helpers = [
        _proc(200, "claude", ["claude"]),
        _proc(201, "omarchy-agent-a"),
        _proc(202, "python3", ["python3", "/cfg/agent-knowledge/mcp/run.py"]),
        _proc(203, "node-MainThread", ["node", "/proj/browser-driver/dist/mcp.js"]),
        _proc(204, "uv", ["uv", "tool", "uvx", "--from", "git+https://x", "se-mcp"]),
        _proc(205, "python", ["/cache/bin/python", "/cache/bin/series-engine-mcp"]),
    ]

    def info(*extra: dict[str, object]) -> dict[str, object]:
        return {
            "shell_pid": 100,
            "foreground_process_group_id": 200,
            "foreground_processes": [*helpers, *extra],
        }

    herdr = _Herdr(
        panes=[
            _pane("wAO:p-done", cwd=str(wt_done)),
            _pane("wAO:p-dirty", cwd=str(wt_dirty)),
            _pane("wAO:p-focus", cwd=str(wt_done), focused=True),
            _pane("wAO:p-int", cwd=str(wt_done)) | {"tab_label": "int:pair"},
            _pane("wAO:p-ovr", cwd=str(wt_done)),
            _pane("wAO:p-oversee", cwd=str(wt_done)),
            _pane("wAO:p-pytest", cwd=str(wt_done)),
            _pane("wAO:p-ruff", cwd=str(wt_done)),
        ],
        agents=[
            {"pane_id": p, "name": n}
            for p, n in (
                ("wAO:p-done", "ao-d-done-mcp"),
                ("wAO:p-dirty", "ao-d-dirty-mcp"),
                ("wAO:p-focus", "ao-d-done-mcp"),
                ("wAO:p-int", "ao-d-done-mcp"),
                ("wAO:p-ovr", "ovr-ap"),
                ("wAO:p-oversee", "oversee"),
                ("wAO:p-pytest", "ao-d-done-mcp"),
                ("wAO:p-ruff", "ao-d-done-mcp"),
            )
        ],
        proc_info={
            "wAO:p-done": info(),
            "wAO:p-dirty": info(),
            "wAO:p-pytest": info(
                _proc(206, "uv", ["uv", "run", "--locked", "pytest", "/cfg/mcp/run.py"])
            ),
            "wAO:p-ruff": info(
                _proc(207, "bash", ["bash", "-c", "python3 /cfg/mcp/run.py"])
            ),
        },
    )
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-done") is False
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-pytest") is True
    assert clean_receipt.pane_has_live_children(herdr, "wAO:p-ruff") is True
    for extra in (
        _proc(208, "python3", ["python3", "tests/test_mcp_server.py"]),
        _proc(209, "vitest", ["vitest", "run", "/proj/browser-driver/dist/mcp.js"]),
        _proc(210, "bash", ["bash", "-lc", "python3 /cfg/mcp/run.py"]),
    ):
        herdr.proc_info["wAO:p-check"] = info(extra)
        assert clean_receipt.pane_has_live_children(herdr, "wAO:p-check") is True
    res = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert res.closed_panes == ("wAO:p-done", "wAO:p-dirty")
    assert (wt_dirty / "README.md").read_text("utf-8") == "dirty\n"
    assert res.held_lines == (
        "skipped wAO:p-pytest (live background task or child process)",
        "skipped wAO:p-ruff (live background task or child process)",
    )


def test_clean_routes_dirty_reports_to_division_lead_and_oversee_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, cfg_dir = tmp_path / "state" / "agent-ops", tmp_path / "cfg" / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    auth, orders, clean_r, orphan = (
        tmp_path / n for n in ("auth", "orders", "clean", "orphan")
    )
    for repo, fn, body in (
        (auth, "auth.py", "dirty-auth\n"),
        (orders, "order.py", ""),
        (clean_r, "keep.py", ""),
        (orphan, "solo.py", "dirty-orphan\n"),
    ):
        _init_repo(repo, fn)
        if body:
            _ = (repo / fn).write_text(body, "utf-8")
    (auth / "sub").mkdir()
    run_wt = orders / ".worktrees" / "run-r-end-build"
    _ = _git(orders, "worktree", "add", "-q", "-b", "run/r-end-build", str(run_wt))
    _ = (run_wt / "order.py").write_text("dirty-order\n", "utf-8")
    _ = (clean_r / "untracked.txt").write_text("ignore\n", "utf-8")
    (st_dir / "runs" / "r-end").mkdir(parents=True)
    _ = (st_dir / "runs/r-end/run.json").write_text('{"status":"ended"}', "utf-8")
    cfg_dir.mkdir(parents=True)
    _ = (cfg_dir / "config.toml").write_text(
        f'[divisions.sys]\nrepos = ["{auth}", "{clean_r}"]\n[divisions.hh-finance]\nrepos = ["{orders}"]\n',
        "utf-8",
    )
    seen_before_close: list[tuple[int, ...]] = []

    class _OrderedHerdr(_Herdr):
        def __call__(self, args: Sequence[str]) -> CommandResult:
            if tuple(args[:2]) == ("pane", "close"):
                seen_before_close.append(
                    tuple(
                        len(handoffs.read_handoffs(st_dir / f"handoffs/{d}.json"))
                        for d in ("sys", "hh-finance", "oversee")
                    )
                )
            return super().__call__(args)

    def mk(
        ws: str, pid: str, cwd: Path, status: str = "done", **extra: object
    ) -> dict[str, object]:
        return {
            "workspace_id": ws,
            "pane_id": pid,
            "agent_status": status,
            "focused": False,
            "cwd": str(cwd),
            **extra,
        }

    ws_rows: list[dict[str, object]] = [
        {"workspace_id": w, "label": lbl}
        for w, lbl in (("wS", "sys:ao"), ("wF", "hh:ao"), ("wG", "ao"))
    ]
    herdr = _OrderedHerdr(
        panes=[
            mk("wS", "wS:p1", auth),
            mk("wS", "wS:p2", auth / "sub", status="idle", idle_since=10.0),
            mk("wF", "wF:p-run", run_wt),
            mk("wS", "wS:p-clean", clean_r),
            mk("wG", "wG:p-orp", orphan),
            mk("wS", "wS:p-work", auth, status="working"),
            mk("wS", "wS:p-foc", auth, focused=True),
            mk("wS", "wS:p-int", auth, tab_label="int:chat"),
            mk("wS", "wS:p-ovr", auth),
            mk("wS", "wS:p-ov", auth),
        ],
        agents=[
            {"pane_id": "wS:p-ovr", "name": "ovr-sys"},
            {"pane_id": "wS:p-ov", "name": "oversee"},
        ],
        workspaces=ws_rows,
    )
    want = ("wS:p1", "wS:p2", "wF:p-run", "wS:p-clean", "wG:p-orp")
    dry_opt, opt = clean.CleanOptions(dry_run=True), clean.CleanOptions()
    dry = clean.run_clean(dry_opt, now=1000.0, runner=herdr, state_dir=st_dir)
    assert (dry.closed_panes, len(dry.dirty_lines), herdr.closed) == (want, 3, [])
    assert briefs.list_briefs(state_dir=st_dir) == []
    res = clean.run_clean(opt, now=1005.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, seen_before_close) == (want, [(1, 1, 1)] * 5)
    assert (auth / "auth.py").read_text("utf-8") == "dirty-auth\n"
    assert (run_wt / "order.py").read_text("utf-8") == "dirty-order\n"
    assert (orphan / "solo.py").read_text("utf-8") == "dirty-orphan\n"
    by_div = {b.division: b for b in briefs.list_briefs(state_dir=st_dir)}
    assert set(by_div) == {"sys", "hh-finance", "oversee"}
    assert all(b.severity == "blocker" for b in by_div.values())
    s_sys, s_fin = by_div["sys"].summary, by_div["hh-finance"].summary
    assert s_sys.count(f"cwd: {auth.resolve()}") == 1
    assert all(
        k in s_sys
        for k in ("wS:p1, wS:p2", "branch: main", "M auth.py", "1 file changed")
    )
    fin_keys = (
        f"repo: {orders.resolve()}",
        f"cwd: {run_wt.resolve()}",
        "branch: run/r-end-build",
        "M order.py",
    )
    assert all(k in s_fin for k in fin_keys)
    assert f"cwd: {orphan.resolve()}" in by_div["oversee"].summary
    sys_h = st_dir / "handoffs/sys.json"
    (h_sys,) = handoffs.read_handoffs(sys_h)
    want_id = dirty_report.receipt_id("sys", [str(auth.resolve())])
    assert (h_sys.title, h_sys.id) == (dirty_report.HANDOFF_TITLE, want_id)
    assert "--mode garden" in h_sys.message
    snap = dirty_report.dirty_cwd_snapshot(clean.make_runner("git"), str(auth))
    assert snap is not None
    _ = dirty_report.file_division_reports(
        [(snap, "sys", ["wS:p1"])], state_dir=st_dir, moment=1008.0
    )
    assert len(handoffs.read_handoffs(sys_h)) == 1
    herdr.panes = [mk("wS", "wS:p3", auth)]
    res3 = clean.run_clean(opt, now=1010.0, runner=herdr, state_dir=st_dir)
    assert (res3.closed_panes, len(briefs.list_briefs("sys", state_dir=st_dir))) == (
        ("wS:p3",),
        1,
    )
    _ = briefs.resolve_brief(by_div["sys"].id, state_dir=st_dir)
    _ = handoffs.mark_done(h_sys.id, now=1011.0)
    _ = dirty_report.file_division_reports(
        [(snap, "sys", ["wS:p4"])], state_dir=st_dir, moment=1012.0
    )
    assert sum(h.done is None for h in handoffs.read_handoffs(sys_h)) == 1
