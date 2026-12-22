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
    _ = subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path.resolve()


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(PROJECTS_ROOT_ENV, str(tmp_path))
    return tmp_path


def test_projects_root_defaults_and_worker_env() -> None:
    default = DEFAULT_PROJECTS_ROOT.expanduser()
    assert projects_root({}) == default == Path.home() / "projects"
    assert projects_root({PROJECTS_ROOT_ENV: "  "}) == default

    assert env_pairs("/home/user/Work/") == ((PROJECTS_ROOT_ENV, "/home/user/Work"),)
    assert env_pairs("") == ()


def test_projects_root_reads_local_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = tmp_path / "agent-ops/config.toml"
    config.parent.mkdir()
    default = DEFAULT_PROJECTS_ROOT.expanduser()
    for text, expected in (
        ('[paths]\nprojects_root = "/srv/projects"\n', Path("/srv/projects")),
        ('[paths]\nprojects_root = "~/code"\n', Path.home() / "code"),
        ("[paths]\nprojects_root = 3\n", default),
        ("[paths\n", default),
    ):
        _ = config.write_text(text, encoding="utf-8")
        assert projects_root({}) == expected, text
        assert projects_root({PROJECTS_ROOT_ENV: "/srv/other"}) == Path("/srv/other")


def test_remote_dispatch_passes_repo_root_to_worker(tmp_path: Path) -> None:
    def herdr(args: Sequence[str]) -> CommandResult:
        if args[0:2] == ["workspace", "list"]:
            return CommandResult(0, '{"result":{"workspaces":[]}}')
        if args[:2] == ["pane", "rename"]:
            return CommandResult(0)
        assert args[:2] == ["workspace", "create"]
        assert ("--env", f"{PROJECTS_ROOT_ENV}=/home/user/Work") in itertools.pairwise(
            args
        )
        return CommandResult(
            0, '{"result":{"root_pane":{"workspace_id":"w1","pane_id":"p1"}}}'
        )

    ctx = dispatch_context.DispatchContext(
        tmp_path,
        divisions.Division("agent-practice"),
        "build",
        "d-1",
        None,
        launch_cwd="/mnt/data/offload/dispatch-d-1",
        offload_host=OffloadHost("laptop", "laptop", repo_root="/home/user/Work"),
    )
    assert dispatch_context.open_pane(herdr, ctx) == ("w1", "p1", "")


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
        cwd=str(work), tool_input={"file_path": "/srv/projects/repo-a/src/app.py"}
    )
    assert isolation.pre_tool_reason(env, main_path) == ""
