"""Keep dispatches local when their task names something only this machine has."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from agent_ops import dispatch_offload, offload_guard

if TYPE_CHECKING:
    from pathlib import Path


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_toml: str) -> None:
    cfg = tmp_path / "cfg"
    (cfg / "agent-practice").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    _ = (cfg / "agent-practice" / "host.toml").write_text(host_toml, encoding="utf-8")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


NARNIA_GARDEN_TASK = (
    "Remove the fully merged worktree and branch dispatch/d-20261213-1704-7fea "
    "(at a60935a, already an ancestor of main 2c7672f; its Grok pane wT0:pA was "
    "closed). Verify it is an ancestor of main and the worktree is clean before "
    "removing. Do not touch dispatch/d-20261213-1856-73ad (live Grok worker). No "
    "pushes. File a brief when done."
)


def _repo_with_remote(tmp_path: Path, local_only: str) -> Path:
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    _ = subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True
    )
    _ = subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "a",
    )
    _ = _git(repo, "remote", "add", "origin", str(remote))
    _ = _git(repo, "push", "-q", "origin", "main", "main:shared/topic")
    _ = _git(repo, "fetch", "-q", "origin")
    _ = _git(repo, "branch", "shared/topic", "origin/shared/topic")
    _ = _git(repo, "branch", local_only)
    return repo


@pytest.mark.parametrize("mode", ["garden", "build", "investigate", "review"])
def test_narnia_garden_task_naming_a_dispatch_branch_stays_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    host = '[offload_policy]\ndefault_machine = "auto"\n\n[[offload]]\nname = "basement"\nssh_host = "x"\n'
    _ = _env(tmp_path, monkeypatch, host)
    why = offload_guard.main_only_reason(NARNIA_GARDEN_TASK, mode, ("/main/projects",))
    assert "dispatch/d-20261213-1704-7fea" in why
    job = (NARNIA_GARDEN_TASK, mode, None)
    for asked in ("", "auto", "offload"):
        assert dispatch_offload.launch_machine(asked, False, job)[0] == "local"
    own_cleanup = "basement" if mode == "garden" else "local"
    assert dispatch_offload.launch_machine("basement", False, job)[0] == own_cleanup


@pytest.mark.parametrize(
    "task",
    [
        "Remove /x/omarchy-narnia-theme/.worktrees/dispatch-d-20261213-1704-7fea.",
        "Clean the stale checkout under .worktrees/ in omarchy-narnia-theme.",
        "Review the work d-20261213-1704-7fea left behind.",
    ],
)
def test_worktree_paths_and_dispatch_ids_are_main_only(task: str) -> None:
    assert offload_guard.main_only_reason(task, "garden", ("/main/projects",))


def test_resolved_roots_are_named_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real-projects"
    real.mkdir()
    alias = tmp_path / "projects"
    alias.symlink_to(real)
    monkeypatch.setenv("AGENT_OPS_PROJECTS_ROOT", str(alias))
    roots = offload_guard.state_roots()
    assert str(alias) in roots
    assert str(real) in roots
    task = f"Tidy {real}/omarchy-narnia-theme."
    assert offload_guard.main_only_reason(task, "garden", roots)


def test_branch_no_remote_carries_keeps_the_task_local(tmp_path: Path) -> None:
    repo = _repo_with_remote(tmp_path, "fix/narnia-colors")
    task = "Rebase fix/narnia-colors onto main and delete it."
    assert "fix/narnia-colors" in offload_guard.local_branch_reason(task, repo)
    assert offload_guard.keep_local("basement", task, "build", repo) == "local"
    assert offload_guard.keep_local("basement", task, "garden", repo) == "basement"
    shared = "Rebase shared/topic onto main."
    assert offload_guard.local_branch_reason(shared, repo) == ""
    assert offload_guard.keep_local("basement", shared, "garden", repo) == "basement"
    assert (
        offload_guard.keep_local("basement", "Fix lint on main.", "build", repo)
        == "basement"
    )
