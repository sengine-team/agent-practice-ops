"""Tests for receipt-based ``agent-ops clean``, live child detection, and ``--force``."""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

from _clean_helpers import FakeHerdr as _Herdr
from _clean_helpers import configure_divisions
from _clean_helpers import git as _git
from _clean_helpers import init_repo as _init_repo
from _clean_helpers import make_worktree as _worktree
from _clean_helpers import pane as _pane
from agent_ops import (
    briefs,
    clean,
    clean_cli,
    clean_idle_store,
    clean_receipt,
    dirty_report,
    handoffs,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest
    from agent_ops.commands import CommandResult


def _write_launch(
    st_dir: Path, did: str, pane: str, agent: str, **details: object
) -> None:
    folder = st_dir / "dispatches"
    folder.mkdir(parents=True, exist_ok=True)
    row = {
        "dispatch_id": did,
        "division": "agent-practice",
        "agent": agent,
        "pane": pane,
        **details,
    }
    _ = (folder / f"{did}.json").write_text(json.dumps(row), "utf-8")


def _proc(pid: int, name: str, argv: list[str] | None = None) -> dict[str, object]:
    if argv is None:
        return {"pid": pid, "name": name}
    return {"pid": pid, "name": name, "argv": argv, "cmdline": " ".join(argv)}


def test_clean_holds_done_agy_until_background_footer_clears(tmp_path: Path) -> None:
    pid = "wAO:p-agy"
    herdr = _Herdr(
        panes=[_pane(pid, status="done", agent="agy")],
        visible={pid: "  1 task(s) · /tasks\n"},
    )
    opts = clean.CleanOptions(include_done=True)
    held = clean.run_clean(opts, runner=herdr, state_dir=tmp_path)
    assert herdr.closed == []
    assert held.held_lines == (
        f"skipped {pid} (live background task or child process)",
    )

    herdr.visible[pid] = "  0 task(s) · /tasks\n"
    assert clean.run_clean(opts, runner=herdr, state_dir=tmp_path).closed_panes == (
        pid,
    )


def test_clean_holds_offloaded_worker_on_its_host_until_manual_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir = tmp_path / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    did = "d-20261214-0650-7cfd"
    wt = tmp_path / "offload" / f"dispatch-{did}"
    wt.mkdir(parents=True)
    herdr = _Herdr(panes=[_pane("wAO:p-agy", status="done", cwd=wt)])

    first = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert first.closed_panes == ()
    assert first.held_panes == ("wAO:p-agy",)
    assert first.held_lines == ("skipped wAO:p-agy (missing completion receipt)",)

    _ = briefs.auto_brief_on_stop(
        {"AGENT_OPS_DISPATCH_ID": did, "AGENT_OPS_DIVISION": "agent-practice"}
    )
    ask = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Need decision", "A or B", "decision", run_id=did
        )
    )
    idle_h = _Herdr(
        panes=[_pane("wAO:p-idle", status="idle", cwd=wt) | {"idle_since": 10.0}]
    )
    held_idle = clean.run_clean(now=1010.0, runner=idle_h, state_dir=st_dir)
    assert (held_idle.closed_panes, held_idle.held_lines) == (
        (),
        (f"skipped wAO:p-idle (waiting on lead: open brief {ask.id})",),
    )
    second = clean.run_clean(now=1010.0, runner=herdr, state_dir=st_dir)
    assert (second.closed_panes, second.held_lines) == (
        (),
        (f"skipped wAO:p-agy (waiting on lead: open brief {ask.id})",),
    )

    _ = briefs.resolve_brief(ask.id)
    third = clean.run_clean(now=1030.0, runner=idle_h, state_dir=st_dir)
    assert (third.closed_panes, third.held_panes) == (("wAO:p-idle",), ())


def test_clean_counts_archived_resolved_brief_as_completion_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, did = tmp_path / "agent-ops", "d-20261214-0700-abcd"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    _write_launch(st_dir, did, "wAO:p-arch", "ao-arch")
    arch = st_dir / "archive" / "briefs"
    arch.mkdir(parents=True)
    b = briefs.Brief(
        "b-a1",
        "agent-practice",
        "Done",
        "ok",
        "decision",
        100.0,
        run_id=did,
        resolved=200.0,
    )
    _ = (arch / "agent-practice.jsonl").write_text(
        json.dumps(b.to_dict()) + "\n", "utf-8"
    )
    herdr = _Herdr(panes=[_pane("wAO:p-arch", status="done")])
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, res.held_panes) == (("wAO:p-arch",), ())


def test_clean_holds_active_worktree_with_only_decision_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = _worktree(st_dir, root, "d-dec")
    _ = (wt / "README.md").write_text("committed\n", "utf-8")
    _ = _git(wt, "commit", "-q", "-am", "done")
    _write_launch(st_dir, "d-dec", "wAO:p-dec", "ao-d-dec")
    ask = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Charter", "Added", "decision", run_id="d-dec"
        )
    )
    herdr = _Herdr(panes=[_pane("wAO:p-dec", status="idle") | {"idle_since": 10.0}])
    held = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert (held.closed_panes, held.held_lines) == (
        (),
        (f"skipped wAO:p-dec (waiting on lead: open brief {ask.id})",),
    )
    _ = briefs.resolve_brief(ask.id)
    assert clean.run_clean(now=1003.0, runner=herdr, state_dir=st_dir).held_lines == (
        "skipped wAO:p-dec (active dispatch)",
    )
    herdr.panes[0]["agent_status"] = "stopped"
    assert clean.run_clean(now=1006.0, runner=herdr, state_dir=st_dir).closed_panes == (
        "wAO:p-dec",
    )
    assert wt.is_dir()


def test_clean_force_bypasses_receipt_and_dirty_holds_for_focused_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    configure_divisions(monkeypatch, tmp_path / "cfg", {"agent-practice": [root]})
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

    normal = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert normal.closed_panes == ()
    assert normal.held_lines == (
        "skipped wAO:p-force (missing completion receipt)",
        "skipped wAO:p-focus (missing completion receipt)",
    )

    forced = clean.run_clean(
        clean.CleanOptions(force=True), now=1005.0, runner=herdr, state_dir=st_dir
    )
    assert forced.closed_panes == ("wAO:p-force", "wAO:p-focus")
    assert (dirty / "README.md").read_text("utf-8") == "unsaved\n"
    assert len(briefs.list_briefs("agent-practice", state_dir=st_dir)) == 1
    assert handoffs.read_handoffs(st_dir / "handoffs/agent-practice.json") == []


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
        dirty_lines=("reported 1 dirty cwd(s) to sys (b-1, h-1)",),
    )
    monkeypatch.setattr(clean, "run_clean", lambda _opts: fake_res)
    rc = clean_cli.cmd_clean_args(parser.parse_args(["--dry-run"]))
    out = capsys.readouterr().out
    assert rc == 0
    assert "skipped 2 pane(s)" in out
    assert "clean: skipped wAO:p1 (missing completion receipt)" in out
    assert "clean: reported 1 dirty cwd(s) to sys (b-1, h-1)" in out


def test_clean_ignores_agent_mcp_helpers_and_zombies_but_holds_real_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt_done = _worktree(st_dir, root, "d-done-mcp", status="failed")
    wt_dirty = _worktree(st_dir, root, "d-dirty-mcp", status="reaped")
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
        _proc(205, "python", ["/cache/bin/python", "/cache/bin/data-engine-mcp"]),
        _proc(211, "bash", ["bash", "/home/u/.local/bin/docgraph-host", "d", "mcp"]),
        _proc(212, "bwrap", ["/usr/bin/bwrap", "agent-practice-docs", "mcp"]),
    ]

    def info(*extra: dict[str, object]) -> dict[str, object]:
        return {
            "shell_pid": 100,
            "foreground_process_group_id": 200,
            "foreground_processes": [*helpers, *extra],
        }

    herdr = _Herdr(
        panes=[
            _pane("wAO:p-done", "unknown", cwd=str(wt_done)),
            _pane("wAO:p-dirty", "unknown", cwd=str(wt_dirty)),
            _pane("wAO:p-focus", cwd=str(wt_done), focused=True),
            _pane("wAO:p-int", cwd=str(wt_done), tab_label="int:pair"),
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
        _proc(213, "pytest", ["pytest", "-q"]),
    ):
        herdr.proc_info["wAO:p-check"] = info(extra)
        assert clean_receipt.pane_has_live_children(herdr, "wAO:p-check") is True
    res = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert res.closed_panes == ("wAO:p-done", "wAO:p-focus")
    assert (wt_dirty / "README.md").read_text("utf-8") == "dirty\n"
    assert res.held_lines == (
        "skipped wAO:p-pytest (live background task or child process)",
        "skipped wAO:p-ruff (live background task or child process)",
        "skipped wAO:p-dirty (uncommitted worktree changes)",
    )


def test_clean_closes_read_only_panes_in_dirty_primary_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, repo, linked = (tmp_path / name for name in ("state", "repo", "linked"))
    configure_divisions(monkeypatch, tmp_path / "cfg", {"sys": [repo]})
    _init_repo(repo, "README.md")
    _ = _git(repo, "worktree", "add", "-q", "-b", "linked", str(linked))
    subdir = repo / "subdir"
    subdir.mkdir()
    _ = (repo / "README.md").write_text("primary edit\n", "utf-8")
    _ = (linked / "README.md").write_text("linked edit\n", "utf-8")
    workers = (
        ("review", "review", repo, subdir, []),
        ("investigate", "investigate", subdir, repo, []),
        ("build", "build", repo, repo, ["README.md"]),
        ("scoped-review", "review", repo, repo, ["README.md"]),
        ("linked", "review", linked, linked, []),
        ("mixed", "review", repo, linked, []),
        ("uncertain", "review", repo, repo / "missing", []),
    )
    panes = [_pane("wAO:p-unknown", cwd=repo)]
    for name, mode, cwd, foreground, write_paths in workers:
        did, pid = f"d-{name}", f"wAO:p-{name}"
        _write_launch(
            st_dir,
            did,
            pid,
            f"ao-{name}",
            repo=str(cwd),
            mode=mode,
            write_paths=write_paths,
            machine="local",
        )
        _ = briefs.add_brief(
            briefs.BriefInput("agent-practice", "Finished", "Done", "info", run_id=did),
            state_dir=st_dir,
        )
        panes.append(_pane(pid, cwd=cwd, foreground_cwd=str(foreground)))

    herdr = _Herdr(panes=panes)
    result = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)

    assert result.closed_panes == ("wAO:p-review", "wAO:p-investigate")
    assert herdr.closed == list(result.closed_panes)
    assert set(result.held_lines) == {
        f"skipped wAO:p-{name} (uncommitted worktree changes)"
        for name in (
            "build",
            "scoped-review",
            "linked",
            "mixed",
            "uncertain",
            "unknown",
        )
    }
    assert result.dirty_lines
    assert (repo / "README.md").read_text("utf-8") == "primary edit\n"
    assert (linked / "README.md").read_text("utf-8") == "linked edit\n"


def test_clean_routes_dirty_reports_to_division_lead_and_oversee_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir = tmp_path / "state" / "agent-ops"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    auth, orders, clean_r, orphan = (
        tmp_path / n for n in ("auth", "orders", "clean", "orphan")
    )
    for repo, fn, body in (
        (auth, "auth.py", "dirty-auth\n"),
        (orders, "order.py", "v1\n"),
        (clean_r, "keep.py", "v1\n"),
        (orphan, "solo.py", "dirty-orphan\n"),
    ):
        _init_repo(repo, fn)
        _ = (repo / fn).write_text(body, "utf-8")
    (auth / "sub").mkdir()
    run_wt = orders / ".worktrees" / "run-r-end-build"
    _ = _git(orders, "worktree", "add", "-q", "-b", "run/r-end-build", str(run_wt))
    _ = (run_wt / "order.py").write_text("dirty-order\n", "utf-8")
    _ = (clean_r / "untracked.txt").write_text("ignore\n", "utf-8")
    (st_dir / "runs" / "r-end").mkdir(parents=True)
    _ = (st_dir / "runs/r-end/run.json").write_text('{"status":"ended"}', "utf-8")
    cfg = {"sys": [auth, clean_r], "demo-orders": [orders]}
    configure_divisions(monkeypatch, tmp_path / "cfg", cfg)
    seen_before_close: list[tuple[int, ...]] = []

    class _OrderedHerdr(_Herdr):
        def __call__(self, args: Sequence[str]) -> CommandResult:
            if tuple(args[:2]) == ("pane", "close"):
                seen_before_close.append(
                    tuple(
                        len(briefs.list_briefs(d, state_dir=st_dir))
                        for d in ("sys", "demo-orders", "oversee")
                    )
                )
            return super().__call__(args)

    ws_rows: list[dict[str, object]] = [
        {"workspace_id": w, "label": lbl}
        for w, lbl in (("wS", "sys:ao"), ("wF", "hh:ao"), ("wG", "ao"))
    ]
    herdr = _OrderedHerdr(
        panes=[
            _pane("wS:p1", cwd=auth),
            _pane("wS:p2", cwd=auth / "sub", status="idle", idle_since=10.0),
            _pane("wF:p-run", cwd=run_wt),
            _pane("wS:p-clean", cwd=clean_r),
            _pane("wG:p-orp", cwd=orphan),
            _pane("wS:p-work", cwd=auth, status="working"),
            _pane("wS:p-foc", cwd=auth, focused=True),
            _pane("wS:p-int", cwd=auth, tab_label="int:chat"),
            _pane("wS:p-ovr", cwd=auth),
            _pane("wS:p-ov", cwd=auth),
        ],
        agents=[
            {"pane_id": "wS:p-ovr", "name": "ovr-sys"},
            {"pane_id": "wS:p-ov", "name": "oversee"},
        ],
        workspaces=ws_rows,
    )
    want = ("wS:p1", "wS:p2", "wF:p-run", "wS:p-clean", "wG:p-orp", "wS:p-foc")
    dry_opt, opt = clean.CleanOptions(dry_run=True), clean.CleanOptions()
    dry = clean.run_clean(dry_opt, now=1000.0, runner=herdr, state_dir=st_dir)
    assert (dry.closed_panes, dry.held_panes, len(dry.dirty_lines), herdr.closed) == (
        (),
        want,
        4,
        [],
    )
    assert briefs.list_briefs(state_dir=st_dir) == []
    res = clean.run_clean(opt, now=1005.0, runner=herdr, state_dir=st_dir)
    assert (res.closed_panes, res.held_panes, seen_before_close) == ((), want, [])
    forced = clean.run_clean(
        clean.CleanOptions(force=True), now=1006.0, runner=herdr, state_dir=st_dir
    )
    assert (forced.closed_panes, seen_before_close) == (want, [(1, 1, 1)] * 6)
    assert (auth / "auth.py").read_text("utf-8") == "dirty-auth\n"
    assert (run_wt / "order.py").read_text("utf-8") == "dirty-order\n"
    assert (orphan / "solo.py").read_text("utf-8") == "dirty-orphan\n"
    by_div = {b.division: b for b in briefs.list_briefs(state_dir=st_dir)}
    assert set(by_div) == {"sys", "demo-orders", "oversee"}
    assert {(b.severity, b.run_id) for b in by_div.values()} == {
        ("blocker", "clean:dirty-panes")
    }
    s_sys, s_fin = by_div["sys"].summary, by_div["demo-orders"].summary
    assert s_sys.count(f"| {auth.resolve()} |") == 1
    assert f"| {clean_r.resolve()} |" in s_sys
    assert all(k in s_sys for k in ("branch=main", "auth.py", "1 file changed"))
    assert all(
        k in s_fin
        for k in ("] orders |", f"| {run_wt.resolve()} |", "branch=run/r-end-build")
    )
    assert f"| {orphan.resolve()} |" in by_div["oversee"].summary
    assert "--mode garden" in s_sys
    assert not (st_dir / "handoffs").exists()
    git = clean.make_runner("git")
    item = dirty_report.inspect_dirty_path(git, auth.resolve())
    for scope in ("panes", "worktrees"):
        assert not dirty_report.report_dirty_items(
            [item], scope=scope, state_dir=st_dir
        )
    assert not (st_dir / "handoffs").exists()
    herdr.panes = [_pane("wS:p3", cwd=auth)]
    res3 = clean.run_clean(opt, now=1010.0, runner=herdr, state_dir=st_dir)
    assert (res3.held_panes, len(briefs.list_briefs("sys", state_dir=st_dir))) == (
        ("wS:p3",),
        1,
    )
    _ = briefs.resolve_brief(by_div["sys"].id, now=1011.0, state_dir=st_dir)
    assert (
        dirty_report.report_dirty_items(
            [item], scope="panes", state_dir=st_dir, now=1012.0
        )
        == ()
    )
    assert briefs.list_briefs("sys", state_dir=st_dir) == []
    _ = dirty_report.report_dirty_items(
        [item],
        scope="panes",
        state_dir=st_dir,
        now=1011.0 + dirty_report.RESOLVED_COOLDOWN_SECONDS + 1.0,
    )
    assert len(briefs.list_briefs("sys", state_dir=st_dir)) == 1
    assert not (st_dir / "handoffs").exists()


def test_pycache_only_worktree_is_not_dirty(tmp_path: Path) -> None:
    wt = _worktree(tmp_path / "st", tmp_path / "repo", "d-pyc")
    (wt / "__pycache__").mkdir()
    _ = (wt / "__pycache__" / "a.pyc").write_bytes(b"x")
    assert not clean_receipt.worktree_is_dirty(clean.make_runner("git"), str(wt))
    assert dirty_report.probe_dirty(clean.make_runner("git"), str(wt)) is None


def test_pane_is_live_checks_process_then_done_marker_then_footer() -> None:
    footer = "  2 shells · still running\n"
    child = {
        "shell_pid": 100,
        "foreground_process_group_id": 300,
        "foreground_processes": [_proc(300, "pytest", ["pytest", "-q"])],
    }
    mcp_only = {
        "shell_pid": 100,
        "foreground_process_group_id": 200,
        "foreground_processes": [
            _proc(200, "claude", ["claude"]),
            _proc(202, "python3", ["python3", "/cfg/agent-knowledge/mcp/run.py"]),
        ],
    }
    herdr = _Herdr(
        panes=[],
        visible={"p-child": "", "p-footer": footer, "p-quiet": ""},
        proc_info={"p-child": child, "p-footer": mcp_only, "p-quiet": mcp_only},
    )
    live = clean_receipt.pane_is_live
    assert live(herdr, "p-child") is True
    assert live(herdr, "p-child", done=True) is True
    assert live(herdr, "p-footer") is True
    assert live(herdr, "p-footer", done=True) is False
    assert live(herdr, "p-quiet") is False


def test_clean_reaps_orphan_missing_receipt_after_grace_and_keeps_safety_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    _init_repo(root, "README.md")
    dirty_repo = tmp_path / "dirty-repo"
    _init_repo(dirty_repo, "README.md")
    _ = (dirty_repo / "README.md").write_text("unsaved\n", "utf-8")
    active_wt = _worktree(st_dir, tmp_path / "active-repo", "d-active")
    _write_launch(st_dir, "d-ro-done", "wAO:p-done", "ao-ro-done")
    _write_launch(st_dir, "d-ro-idle", "wAO:p-idle", "ao-ro-idle")
    _write_launch(st_dir, "d-ro-dirty", "wAO:p-dirty", "ao-ro-dirty")
    _write_launch(st_dir, "d-ro-live", "wAO:p-live", "ao-ro-live")
    live_child = {
        "shell_pid": 100,
        "foreground_process_group_id": 300,
        "foreground_processes": [_proc(300, "pytest", ["pytest", "-q"])],
    }
    herdr = _Herdr(
        panes=[
            _pane("wAO:p-done", status="done", cwd=root, state_change_seq=1),
            _pane("wAO:p-idle", status="idle", cwd=root, state_change_seq=1)
            | {"idle_since": 100.0},
            _pane("wAO:p-dirty", status="done", cwd=dirty_repo, state_change_seq=1),
            _pane("wAO:p-live", status="done", cwd=root, state_change_seq=1),
            _pane("wAO:p-active", status="done", cwd=active_wt, state_change_seq=1),
        ],
        agents=[
            {"pane_id": "wAO:p-done", "name": "ao-ro-done", "state_change_seq": 1},
            {"pane_id": "wAO:p-idle", "name": "ao-ro-idle", "state_change_seq": 1},
            {"pane_id": "wAO:p-dirty", "name": "ao-ro-dirty", "state_change_seq": 1},
            {"pane_id": "wAO:p-live", "name": "ao-ro-live", "state_change_seq": 1},
            {"pane_id": "wAO:p-active", "name": "ao-d-active", "state_change_seq": 1},
        ],
        proc_info={"wAO:p-live": live_child},
    )

    first = clean.run_clean(now=1000.0, runner=herdr, state_dir=st_dir)
    assert first.closed_panes == ()
    assert set(first.held_panes) == {
        "wAO:p-done",
        "wAO:p-idle",
        "wAO:p-dirty",
        "wAO:p-live",
        "wAO:p-active",
    }

    after_grace = clean.run_clean(now=1000.0 + 45 * 60, runner=herdr, state_dir=st_dir)
    assert set(after_grace.closed_panes) == {"wAO:p-done", "wAO:p-idle"}
    assert any(
        "wAO:p-done" in line and "missing completion receipt past 45m" in line
        for line in after_grace.closure_lines
    )
    assert set(after_grace.held_panes) == {"wAO:p-dirty", "wAO:p-live", "wAO:p-active"}
    assert (
        "skipped wAO:p-dirty (uncommitted worktree changes)" in after_grace.held_lines
    )
    assert (
        "skipped wAO:p-live (live background task or child process)"
        in after_grace.held_lines
    )
    assert "skipped wAO:p-active (missing completion receipt)" in after_grace.held_lines


def test_remote_orphan_in_ordinary_checkout_still_waits_for_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    pid, did = "wAO:p-remote", "d-20261214-0650-7cfd"
    _write_launch(state, did, pid, "ao-remote", machine="remote-test")
    config = tmp_path / "config" / "agent-practice"
    config.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent))
    _ = (config / "host.toml").write_text(
        '[[offload]]\nname = "remote-test"\nherdr_machine = "remote-test"\n'
        'ssh_host = "remote-test"\nworkspace_root = "/remote/offload"\n',
        encoding="utf-8",
    )
    local = _Herdr(panes=[])
    remote = _Herdr(panes=[_pane(pid, status="done") | {"cwd": "/remote/project"}])

    def run(args: Sequence[str]) -> CommandResult:
        return (
            remote(args[2:])
            if list(args[:2]) == ["--machine", "remote-test"]
            else local(args)
        )

    assert (
        "ao-remote" not in clean_idle_store.load_idle_context(state).dispatch_by_agent
    )
    for now in (1000.0, 1000.0 + 2700):
        result = clean.run_clean(now=now, runner=run, state_dir=state)
        assert result.held_panes == (f"remote-test/{pid}",)
        assert remote.closed == []
