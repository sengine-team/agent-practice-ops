"""Every projects-root consumer follows an offload host's ``repo_root``, not main's path."""

from __future__ import annotations

import itertools
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    dispatch_context,
    dispatch_worker,
    divisions,
    divisions_match,
    garden,
    isolation,
    prompt_snapshot,
    release_auth,
)
from agent_ops.commands import CommandResult
from agent_ops.isolation import PreToolCall
from agent_ops.offload_host import OffloadHost
from agent_ops.projects_root import (
    DEFAULT_PROJECTS_ROOT,
    PROJECTS_ROOT_ENV,
    env_pairs,
    projects_root,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _ = subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path.resolve()


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Legion-style ``/home/ntw/Work`` stand-in carried in the worker env."""
    root = (tmp_path / "Work").resolve()
    root.mkdir()
    monkeypatch.setenv(PROJECTS_ROOT_ENV, str(root))
    return root


def test_default_root_is_unchanged_on_main() -> None:
    assert projects_root({}) == DEFAULT_PROJECTS_ROOT == Path("/mnt/work/projects")
    assert projects_root({PROJECTS_ROOT_ENV: "  "}) == DEFAULT_PROJECTS_ROOT


def test_only_a_set_repo_root_is_carried() -> None:
    assert env_pairs("/home/ntw/Work/") == ((PROJECTS_ROOT_ENV, "/home/ntw/Work"),)
    assert env_pairs("") == ()


def test_remote_dispatch_passes_repo_root_to_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        calls.append(list(args))
        if args[0:2] == ["workspace", "list"]:
            return CommandResult(0, '{"result":{"workspaces":[]}}')
        return CommandResult(
            0, '{"result":{"root_pane":{"workspace_id":"w1","pane_id":"p1"}}}'
        )

    monkeypatch.setattr(dispatch_context.pane_tmp, "allocate", lambda _key: tmp_path)
    monkeypatch.setattr(dispatch_context.pane_tmp, "finalize", lambda *_args: None)
    ctx = dispatch_context.DispatchContext(
        tmp_path,
        divisions.Division("agent-practice"),
        "build",
        "d-1",
        None,
        launch_cwd="/mnt/data/offload/dispatch-d-1",
        offload_host=OffloadHost("legion", "legion", repo_root="/home/ntw/Work"),
    )
    assert dispatch_context.open_pane(herdr, ctx) == ("w1", "p1", "")
    created = next(c for c in calls if c[:2] == ["workspace", "create"])
    passed = [v for flag, v in itertools.pairwise(created) if flag == "--env"]
    assert f"{PROJECTS_ROOT_ENV}=/home/ntw/Work" in passed


def test_repo_lookups_use_the_carried_root(work: Path) -> None:
    repo = _git_repo(work / "agent-practice-ops")
    env = {"AGENT_OPS_REPO": "agent-practice-ops", PROJECTS_ROOT_ENV: str(work)}
    assert release_auth.resolve_repo_root(env, "/elsewhere") == repo
    assert dispatch_worker.resolve_repo("agent-practice-ops") == repo
    assert prompt_snapshot.default_cwd(None) == str(work)
    assert garden.default_repos(0.0) == (repo,)
    div = divisions.Division("agent-practice", repo_prefixes=("agent-practice-",))
    assert divisions_match.division_repos(div, {div.name: div}) == (repo,)


def test_dispatched_writes_are_fenced_inside_the_carried_root(work: Path) -> None:
    repo = _git_repo(work / "repo-a")
    env = {
        "AGENT_OPS_DISPATCH_ID": "d-1",
        "AGENT_OPS_MODE": "build",
        "AGENT_OPS_REPO": "repo-a",
        PROJECTS_ROOT_ENV: str(work),
    }
    inside = PreToolCall(cwd=str(repo), writes=("src/x.py",))
    assert isolation.pre_tool_reason(env, inside) == ""
    outside = PreToolCall(cwd=str(repo), writes=(str(work / "repo-b" / "y.py"),))
    assert "may not write outside its assigned repo" in isolation.pre_tool_reason(
        env, outside
    )


def test_general_staff_reads_and_searches_follow_the_carried_root(work: Path) -> None:
    env = {"AGENT_RUNS_MODE": "route", PROJECTS_ROOT_ENV: str(work)}
    source = str(work / "repo-a" / "src" / "app.py")
    read = PreToolCall(cwd=str(work), tool_input={"file_path": source})
    assert "cannot read repo files" in isolation.pre_tool_reason(env, read)
    grep = PreToolCall(cwd=str(work), is_shell=True, command=f"rg main {work}/repo-a")
    assert "cannot search repo code" in isolation.pre_tool_reason(env, grep)
    main_path = PreToolCall(
        cwd=str(work), tool_input={"file_path": "/mnt/work/projects/repo-a/src/app.py"}
    )
    assert isolation.pre_tool_reason(env, main_path) == ""
