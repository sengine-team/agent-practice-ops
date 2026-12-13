"""Tests for holding dispatched worker panes with unsaved or background work."""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    clean,
    clean_cli,
    clean_hold,
    dispatch_worktree_store,
    handoffs,
)
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_IDLE_FOOTER = (
    "\u276f\n" + "─" * 40 + "\n  ⏵⏵ bypass permissions on · esc to interrupt\n"
)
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


def git_run(cwd: Path, *args: str) -> str:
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


def make_worktree(st_dir: Path, root: Path, did: str, status: str = "active") -> Path:
    wt = root / ".worktrees" / f"dispatch-{did}"
    wt.mkdir(parents=True)
    _ = git_run(wt, "init", "-q")
    _ = (wt / "README.md").write_text("base\n", "utf-8")
    _ = git_run(wt, "add", "README.md")
    _ = git_run(wt, "commit", "-q", "-m", "base")
    base = git_run(wt, "rev-parse", "HEAD")
    rec = dispatch_worktree_store.DispatchWorktree(
        did,
        "agent-practice",
        str(root),
        str(wt),
        f"dispatch/{did}",
        base,
        f"ao-{did}",
        1000.0,
        status,
    )
    dispatch_worktree_store.upsert_record(rec, st_dir)
    return wt


@dataclass
class _Herdr:
    panes: list[dict[str, object]]
    agents: list[dict[str, object]]
    visible: dict[str, str] = field(default_factory=dict)
    prompts: list[tuple[str, str]] = field(default_factory=list)
    fail_prompt: bool = False
    closed: list[str] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> CommandResult:
        head = tuple(args[:2])
        if head == ("pane", "close"):
            self.closed.append(args[2])
            return CommandResult(0, "{}", "")
        if head == ("agent", "read"):
            return CommandResult(0, self.visible.get(args[2], _IDLE_FOOTER), "")
        if head == ("agent", "prompt"):
            if self.fail_prompt:
                return CommandResult(1, "", "agent_not_found")
            self.prompts.append((args[2], args[3]))
            return CommandResult(0, "{}", "")
        lists: dict[tuple[str, ...], dict[str, object]] = {
            ("workspace", "list"): {
                "workspaces": [{"workspace_id": "wAO", "label": "ap:ao"}]
            },
            ("pane", "list"): {"panes": self.panes},
            ("agent", "list"): {"agents": self.agents},
        }
        return CommandResult(0, json.dumps({"result": lists.get(head, {})}), "")


def _worker(pid: str, wt: Path, status: str, seq: int = 1) -> dict[str, object]:
    return {
        "workspace_id": "wAO",
        "pane_id": pid,
        "agent_status": status,
        "focused": False,
        "cwd": str(wt),
        "state_change_seq": seq,
    }


def _agent(pid: str, seq: int = 1) -> dict[str, object]:
    return {"pane_id": pid, "name": f"ao-{pid}", "state_change_seq": seq}


def test_clean_holds_done_workers_with_unsaved_or_background_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    dirty = make_worktree(st_dir, root, "d-dirty")
    _ = (dirty / "README.md").write_text("edited\n", "utf-8")
    shell = make_worktree(st_dir, root, "d-shell")
    briefed = make_worktree(st_dir, root, "d-briefed")
    _ = (briefed / "README.md").write_text("committed\n", "utf-8")
    _ = git_run(briefed, "commit", "-q", "-am", "done")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Blocked", "Work remains", "blocker", run_id="d-briefed"
        )
    )
    dirty_briefed = make_worktree(st_dir, root, "d-dirty-briefed")
    _ = (dirty_briefed / "README.md").write_text("uncommitted\n", "utf-8")
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice",
            "Done",
            "Premature brief",
            "info",
            run_id="d-dirty-briefed",
        )
    )
    merged = make_worktree(st_dir, root, "d-merged", status="merged")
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
        visible={"p-shell": _SHELL_FOOTER, "p-merged": _SHELL_FOOTER},
    )
    res = clean.run_clean(
        clean.CleanOptions(), now=1000.0, runner=herdr, state_dir=st_dir
    )
    assert res.closed_panes == ("p-merged", "p-briefed")
    assert (res.held_panes, res.nudged_panes, herdr.prompts) == (
        ("p-dirty", "p-shell", "p-dirty-briefed"),
        (),
        [],
    )


def test_clean_prompts_a_held_dirty_worker_once_after_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = make_worktree(st_dir, root, "d-slow")
    _ = (wt / "README.md").write_text("edited\n", "utf-8")
    pane, agent = _worker("p-slow", wt, "idle", 5), _agent("p-slow", 5)
    herdr = _Herdr(panes=[pane], agents=[agent])

    def sweep(ts: float, *, dry_run: bool = False) -> clean.CleanResult:
        opts = clean.CleanOptions(dry_run=dry_run)
        return clean.run_clean(opts, now=ts, runner=herdr, state_dir=st_dir)

    first = sweep(1000.0)
    assert (first.closed_panes, first.held_panes) == ((), ())
    held = sweep(1000.0 + 15 * 60)
    assert (held.closed_panes, held.held_panes, held.nudged_panes) == (
        (),
        ("p-slow",),
        (),
    )
    assert sweep(1000.0 + 31 * 60, dry_run=True).nudged_panes == ()
    nudged = sweep(1000.0 + 31 * 60)
    assert (nudged.closed_panes, nudged.nudged_panes) == ((), ("p-slow",))
    (message,) = handoffs.list_handoffs("dispatch:d-slow", inbox=True)
    assert message.id.startswith("h-message-")
    assert message.message.startswith("agent-ops clean")
    assert str(wt) in message.message
    assert herdr.prompts == []

    pane["agent_status"] = "working"
    assert sweep(1000.0 + 34 * 60).held_panes == ()
    pane["agent_status"], pane["state_change_seq"] = "idle", 9
    agent["state_change_seq"] = 9
    _ = sweep(1000.0 + 40 * 60)
    later = sweep(1000.0 + 90 * 60)
    assert (later.held_panes, later.nudged_panes, herdr.prompts) == (
        ("p-slow",),
        (),
        [],
    )

    _ = git_run(wt, "commit", "-q", "-am", "work")
    assert sweep(1000.0 + 91 * 60).held_panes == ("p-slow",)
    _ = briefs.add_brief(
        briefs.BriefInput(
            "agent-practice", "Gate passed", "Done", "info", run_id="d-slow"
        )
    )
    assert sweep(1000.0 + 92 * 60).closed_panes == ("p-slow",)
    herdr.panes.clear()
    _ = sweep(1000.0 + 93 * 60)
    assert clean_hold.load_nudged(st_dir) == {}


def test_clean_nudges_edits_after_a_commit(tmp_path: Path) -> None:
    state = tmp_path / "state"
    wt = make_worktree(state, tmp_path / "repo", "d-edit")
    _ = git_run(wt, "commit", "-q", "--allow-empty", "-m", "work")
    _ = (wt / "new.txt").write_text("unfinished\n")
    pane = _worker("p-edit", wt, "done")
    pane["idle_since"] = 10.0
    herdr = _Herdr([pane], [])
    res = clean.run_clean(now=2000.0, runner=herdr, state_dir=state)
    assert res.nudged_panes == ("p-edit",)


def test_clean_nudge_uses_the_explicit_state_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "default-state"))
    state = tmp_path / "explicit-state"
    wt = make_worktree(state, tmp_path / "repo", "d-explicit")
    _ = (wt / "new.txt").write_text("unfinished\n")
    pane = _worker("p-explicit", wt, "done")
    pane["idle_since"] = 10.0
    herdr = _Herdr([pane], [])

    result = clean.run_clean(now=2000.0, runner=herdr, state_dir=state)

    assert result.nudged_panes == ("p-explicit",)
    inbox = state / "handoffs" / "inbox" / "dispatch:d-explicit.json"
    assert len(handoffs.read_handoffs(inbox)) == 1
    assert not (tmp_path / "default-state" / "agent-ops" / "handoffs").exists()


def test_clean_cli_accepts_nudge_grace() -> None:
    parser = argparse.ArgumentParser()
    clean_cli.configure_clean_parser(parser)
    assert parser.parse_args([]).nudge_grace == "30m"
    assert parser.parse_args(["--nudge-grace", "1h"]).nudge_grace == "1h"


@pytest.mark.parametrize("legacy_notice", [False, True])
def test_clean_holds_done_build_with_hidden_background_work_until_manual_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, legacy_notice: bool
) -> None:
    st_dir, root = tmp_path / "agent-ops", tmp_path / "repo"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    wt = make_worktree(st_dir, root, "d-running")
    _ = (wt / "README.md").write_text("committed while gate runs\n", "utf-8")
    _ = git_run(wt, "commit", "-q", "-am", "work")
    herdr = _Herdr(panes=[_worker("p-running", wt, "done")], agents=[])
    if legacy_notice:
        _ = briefs.add_brief(
            briefs.BriefInput(
                "agent-practice",
                "Dispatched worker stopped (d-running)",
                "Worker d-running stopped without filing a manual brief; "
                "inspect its pane or git status if action is needed.",
                "info",
                run_id="d-running",
            )
        )
    else:
        notice = briefs.auto_brief_on_stop(
            {
                "AGENT_OPS_DISPATCH_ID": "d-running",
                "AGENT_OPS_DIVISION": "agent-practice",
            }
        )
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
    assert res.closed_panes == ("p-running",)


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
