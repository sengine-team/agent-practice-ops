"""Tests for receipt-based ``agent-ops clean``, live child detection, and ``--force``."""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    clean,
    clean_cli,
    clean_receipt,
    dispatch_worktree_store,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pytest


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(cwd),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _worktree(st_dir: Path, root: Path, did: str) -> Path:
    wt = root / ".worktrees" / f"dispatch-{did}"
    wt.mkdir(parents=True)
    _ = _git(wt, "init", "-q")
    _ = (wt / "README.md").write_text("base\n", "utf-8")
    _ = _git(wt, "add", "README.md")
    _ = _git(wt, "commit", "-q", "-m", "base")
    base = _git(wt, "rev-parse", "HEAD")
    rec = dispatch_worktree_store.DispatchWorktree(
        did,
        "agent-practice",
        str(root),
        str(wt),
        f"dispatch/{did}",
        base,
        f"ao-{did}",
        1000.0,
        "active",
    )
    dispatch_worktree_store.upsert_record(rec, st_dir)
    return wt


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


@dataclass
class _Herdr:
    panes: list[dict[str, object]]
    agents: list[dict[str, object]] = field(default_factory=list)
    proc_info: dict[str, dict[str, object]] = field(default_factory=dict)
    closed: list[str] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("pane", "close"):
            self.closed.append(args[2])
            return CommandResult(0, "{}", "")
        if head == ("agent", "read"):
            return CommandResult(0, "ready\n", "")
        if head == ("pane", "process-info") and "--pane" in args:
            pid = args[args.index("--pane") + 1]
            info = self.proc_info.get(pid)
            payload = {"result": {"process_info": info}} if info else {"result": {}}
            return CommandResult(0, json.dumps(payload), "")
        lists: dict[tuple[str, ...], dict[str, object]] = {
            ("workspace", "list"): {
                "workspaces": [{"workspace_id": "wAO", "label": "ap:ao"}]
            },
            ("pane", "list"): {"panes": self.panes},
            ("agent", "list"): {"agents": self.agents},
        }
        return CommandResult(0, json.dumps({"result": lists.get(head, {})}), "")


def _pane(
    pid: str, *, status: str = "done", cwd: str = "", focused: bool = False
) -> dict[str, object]:
    row: dict[str, object] = {
        "workspace_id": "wAO",
        "pane_id": pid,
        "agent_status": status,
        "focused": focused,
    }
    if cwd:
        row["cwd"] = cwd
    return row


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
            "agent-practice",
            "Charter decision",
            "Added module",
            "decision",
            run_id="d-dec",
        )
    )
    herdr = _Herdr(
        panes=[_pane("wAO:p-dec", status="done", cwd=str(wt))],
        agents=[{"pane_id": "wAO:p-dec", "name": "ao-d-dec"}],
    )

    held = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert held.closed_panes == ()
    assert held.held_lines == ("skipped wAO:p-dec (missing completion receipt)",)

    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "CI passed", "All green", "info", run_id="d-dec"
        )
    )
    closed = clean.run_clean(
        clean.CleanOptions(), now=1005.0, runner=herdr, state_dir=st_dir
    )
    assert closed.closed_panes == ("wAO:p-dec",)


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
            {"pid": 200, "name": "agy", "argv": ["agy"], "cmdline": "agy"},
            {
                "pid": 201,
                "name": "bash",
                "argv": [
                    "bash",
                    "/home/ntw/.local/bin/docgraph-host",
                    "agent-practice-docs",
                    "mcp",
                ],
                "cmdline": "bash /home/ntw/.local/bin/docgraph-host agent-practice-docs mcp",
            },
            {
                "pid": 202,
                "name": "bwrap",
                "argv": ["/usr/bin/bwrap", "agent-practice-docs", "mcp"],
                "cmdline": "/usr/bin/bwrap agent-practice-docs mcp",
            },
        ],
    }
    with_pytest = {
        **mcp_only,
        "foreground_processes": [
            *mcp_only["foreground_processes"],
            {
                "pid": 203,
                "name": "pytest",
                "argv": ["pytest", "-q"],
                "cmdline": "pytest -q",
            },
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
    assert normal.held_lines == ("skipped wAO:p-force (uncommitted worktree changes)",)

    forced = clean.run_clean(
        clean.CleanOptions(force=True), now=1005.0, runner=herdr, state_dir=st_dir
    )
    assert forced.closed_panes == ("wAO:p-force",)
    assert forced.closure_lines == ("closed wAO:p-force (forced: agent status done)",)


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
            "skipped wAO:p2 (uncommitted worktree changes)",
        ),
    )
    monkeypatch.setattr(clean, "run_clean", lambda _opts: fake_res)
    rc = clean_cli.cmd_clean_args(parser.parse_args(["--dry-run"]))
    out = capsys.readouterr().out
    assert rc == 0
    assert "skipped 2 pane(s)" in out
    assert "clean: skipped wAO:p1 (missing completion receipt)" in out
    assert "clean: skipped wAO:p2 (uncommitted worktree changes)" in out
