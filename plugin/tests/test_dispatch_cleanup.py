"""``agent-ops dispatch-cleanup``: the single-dispatch worktree carve-out."""

from __future__ import annotations

import fcntl
import hashlib
import json
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    dispatch_cleanup,
    dispatch_cleanup_checks,
    dispatch_worktree_store,
    merge_holds,
)
from agent_ops.commands import CommandResult, make_runner
from agent_ops.dispatch_cleanup import cleanup
from agent_ops.dispatch_cleanup_checks import Refused, Tools
from agent_ops.dispatch_worktree_store import DispatchWorktree

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

ID = "d-x"
AGENT = "agent-x"
SHELL_PID = 4242


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


class World:
    """A temp repo, one dispatch worktree, a fake Herdr and a recording git."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        for args in (
            ("init", "-q", "-b", "master"),
            ("config", "user.email", "t@example.invalid"),
            ("config", "user.name", "t"),
            ("commit", "-q", "--allow-empty", "-m", "base"),
        ):
            _ = _git(self.repo, *args)
        self.base = _git(self.repo, "rev-parse", "HEAD")
        self.wt = tmp_path / "wt"
        _ = _git(
            self.repo, "worktree", "add", "-q", "-b", f"dispatch/{ID}", str(self.wt)
        )
        self.agents: list[str] = []
        self.panes: list[dict[str, object]] = []
        self.procs: list[tuple[int, Path]] = []
        self.git_calls: list[list[str]] = []
        self.herdr_calls: list[list[str]] = []
        real = make_runner("git")

        def git(args: Sequence[str]) -> CommandResult:
            self.git_calls.append(list(args))
            return real(args)

        self.git = git
        self.record()

    def record(self, **changes: object) -> None:
        fields: dict[str, object] = {
            "dispatch_id": ID,
            "division": "ap",
            "repo": str(self.repo),
            "worktree": str(self.wt),
            "branch": f"dispatch/{ID}",
            "base_commit": self.base,
            "agent": AGENT,
            "created_at": time.time(),
            **changes,
        }
        dispatch_worktree_store.upsert_record(DispatchWorktree(**fields))  # pyright: ignore[reportArgumentType]

    def herdr(self, args: Sequence[str]) -> CommandResult:
        self.herdr_calls.append(list(args))
        if list(args[:2]) == ["agent", "list"]:
            rows = [{"name": n} for n in self.agents]
            return CommandResult(0, json.dumps({"result": {"agents": rows}}))
        if list(args[:2]) == ["pane", "list"]:
            return CommandResult(0, json.dumps({"result": {"panes": self.panes}}))
        if list(args[:2]) == ["pane", "process-info"]:
            info = {
                "shell_pid": SHELL_PID,
                "foreground_process_group_id": SHELL_PID,
                "foreground_processes": [{"pid": SHELL_PID, "name": "bash"}],
            }
            return CommandResult(0, json.dumps({"result": {"process_info": info}}))
        return CommandResult(0, "{}")

    def tools(self) -> Tools:
        return Tools(self.git, self.herdr, lambda: self.procs)

    def run(self, *, apply: bool = True) -> dispatch_cleanup.Report:
        return cleanup(ID, apply=apply, tools=self.tools())

    def status(self) -> str:
        rows = dispatch_worktree_store.load_worktrees()
        return next(r.status for r in rows if r.dispatch_id == ID)

    def refused(self) -> str:
        """The refusal code, after checking that nothing changed."""
        with pytest.raises(Refused) as caught:
            _ = self.run()
        assert self.wt.exists()
        assert self.status() == "active"
        return caught.value.code


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _branch_exists(w: World) -> bool:
    return bool(_git(w.repo, "branch", "--list", f"dispatch/{ID}"))


def test_dry_run_changes_nothing(world: World) -> None:
    rep = world.run(apply=False)
    assert world.wt.exists()
    assert _branch_exists(world)
    assert world.status() == "active"
    assert rep.head == world.base


@pytest.mark.parametrize("apply", [False, True])
def test_open_hold_refuses_cleanup(world: World, *, apply: bool) -> None:
    state = dispatch_worktree_store.state_root()
    hold = merge_holds.new_hold(ID, "superseded", "lead")
    _ = merge_holds.add_hold(hold, state_dir=state)
    stores = (state / "dispatch-worktrees.json", merge_holds.store_path(state))
    before = [path.read_bytes() for path in stores]
    world.panes = [{"pane_id": "p1", "cwd": str(world.wt), "agent_status": "unknown"}]
    with pytest.raises(Refused, match="merge hold") as caught:
        _ = world.run(apply=apply)
    assert caught.value.code == "recheck"
    assert ["pane", "close", "p1"] not in world.herdr_calls
    assert _git(world.wt, "rev-parse", f"refs/heads/dispatch/{ID}") == world.base
    assert [path.read_bytes() for path in stores] == before


def test_removes_untouched_worktree_branch_pane_and_record(world: World) -> None:
    world.panes = [{"pane_id": "p1", "cwd": str(world.wt), "agent_status": "unknown"}]
    world.procs = [(SHELL_PID, world.wt)]
    _ = world.run()
    assert not world.wt.exists()
    assert not _branch_exists(world)
    assert world.status() == "reaped"
    assert ["pane", "close", "p1"] in world.herdr_calls
    assert not any("--force" in call for call in world.git_calls)


def test_second_run_is_a_noop(world: World) -> None:
    _ = world.run()
    calls = len(world.git_calls)
    rep = world.run()
    assert "nothing to do" in rep.actions[0]
    assert len(world.git_calls) == calls


def test_dirty_worktree_is_refused(world: World) -> None:
    _ = (world.wt / "new.txt").write_text("x")
    assert world.refused() == "dirty"


def test_own_commits_are_refused_even_when_landed(world: World) -> None:
    _ = _git(world.wt, "commit", "-q", "--allow-empty", "-m", "work")
    _ = _git(world.repo, "merge", "-q", "--ff-only", f"dispatch/{ID}")
    assert world.refused() == "own-commits"


def test_live_agent_is_refused(world: World) -> None:
    world.agents = [AGENT]
    assert world.refused() == "live-agent"


def test_live_pane_cwd_from_a_process_is_refused(world: World) -> None:
    world.procs = [(999, world.wt / "sub")]
    assert world.refused() == "live-cwd"


def test_pane_with_an_agent_is_refused(world: World) -> None:
    world.panes = [{"pane_id": "p1", "cwd": str(world.wt), "agent_status": "working"}]
    assert world.refused() == "pane-agent"


def test_remote_record_is_refused(world: World) -> None:
    launches = dispatch_worktree_store.state_root() / "dispatches"
    launches.mkdir(parents=True)
    _ = (launches / f"{ID}.json").write_text(json.dumps({"machine": "laptop"}))
    assert world.refused() == "remote"


def test_busy_lock_is_refused(world: World) -> None:
    key = hashlib.sha256(str(world.repo.resolve()).encode()).hexdigest()
    path = dispatch_worktree_store.state_root() / "locks" / f"dispatch-{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        assert world.refused() == "lock"


def test_unknown_dispatch_is_refused(world: World) -> None:
    with pytest.raises(Refused) as caught:
        _ = cleanup("d-none", apply=True, tools=world.tools())
    assert caught.value.code == "unknown"


def test_missing_proc_refuses_instead_of_reporting_no_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatch_cleanup_checks, "PROC", tmp_path / "absent")
    with pytest.raises(Refused, match="cannot list process"):
        _ = dispatch_cleanup_checks.proc_cwds()


@pytest.mark.parametrize("apply", [False, True])
def test_nested_repository_refuses_cleanup(world: World, *, apply: bool) -> None:
    exclude = world.repo / ".git" / "info" / "exclude"
    _ = exclude.write_text("vendor/\n", encoding="utf-8")
    nested = world.wt / "vendor"
    nested.mkdir()
    _ = _git(nested, "init", "-q")
    with pytest.raises(Refused, match="nested repository") as caught:
        _ = world.run(apply=apply)
    assert caught.value.code == "nested"
    assert nested.is_dir()
    assert world.status() == "active"
