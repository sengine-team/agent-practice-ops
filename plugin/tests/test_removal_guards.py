"""Every completion path keeps a worktree that holds a nested repository."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    briefs,
    cleanup_git,
    dispatch_worktree_store,
    offload_workspace,
    pipeline_git,
)
from agent_ops.commands import CommandResult, make_runner
from agent_ops.dispatch_worktree_finish import finalize_clean_merge
from agent_ops.dispatch_worktree_store import DispatchWorktree
from agent_ops.offload_host import OffloadHost

if TYPE_CHECKING:
    from collections.abc import Sequence

ID = "d-nest"
BRANCH = f"dispatch/{ID}"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "demo"
    repo.mkdir()
    for args in (
        ("init", "-q", "-b", "master"),
        ("config", "user.email", "t@example.invalid"),
        ("config", "user.name", "t"),
    ):
        _ = _git(repo, *args)
    _ = (repo / ".gitignore").write_text("vendor/\n.worktrees/\n", encoding="utf-8")
    _ = _git(repo, "add", ".gitignore")
    _ = _git(repo, "commit", "-q", "-m", "base")
    tree = repo / ".worktrees" / f"dispatch-{ID}"
    _ = _git(repo, "worktree", "add", "-q", "-b", BRANCH, str(tree))
    return repo, tree


def _nest(tree: Path) -> Path:
    nested = tree / "vendor" / "lib"
    nested.mkdir(parents=True)
    _ = _git(nested, "init", "-q")
    return nested


def _commit(tree: Path) -> str:
    _ = (tree / "work.txt").write_text("work\n", encoding="utf-8")
    _ = _git(tree, "add", "work.txt")
    _ = _git(tree, "commit", "-q", "-m", "work")
    return _git(tree, "rev-parse", "HEAD")


def _record(repo: Path, tree: Path, state: Path) -> DispatchWorktree:
    rec = DispatchWorktree(
        dispatch_id=ID,
        division="ap",
        repo=str(repo),
        worktree=str(tree),
        branch=BRANCH,
        base_commit=_git(repo, "rev-parse", "HEAD"),
        agent="agent-x",
        created_at=time.time(),
    )
    dispatch_worktree_store.upsert_record(rec, state)
    return rec


def _reports(state: Path) -> list[str]:
    rows = briefs.list_briefs(include_resolved=True, state_dir=state)
    return [b.title for b in rows if "nested repository" in b.title]


def test_finished_merge_keeps_nested_tree_and_still_lands(tmp_path: Path) -> None:
    repo, tree = _repo(tmp_path)
    state = tmp_path / "state"
    oid = _commit(tree)
    rec = _record(repo, tree, state)
    nested = _nest(tree)
    _ = _git(repo, "merge", "-q", "--no-ff", "-m", "merge", BRANCH)
    for _attempt in range(2):
        result = finalize_clean_merge(rec, oid, make_runner("git"), state)
        assert result.outcome == "merged"
    assert nested.is_dir()
    assert _git(repo, "rev-parse", BRANCH) == oid
    found = dispatch_worktree_store.find_worktree(ID, state)
    assert found is not None
    assert found.status == "merged"
    assert len(_reports(state)) == 1


def test_pipeline_land_keeps_nested_tree(tmp_path: Path) -> None:
    repo, tree = _repo(tmp_path)
    state = tmp_path / "state"
    rec = _record(repo, tree, state)
    oid = _commit(tree)
    nested = _nest(tree)
    opts = pipeline_git.LandOptions(oid, "master", state_dir=state, local_only=True)
    result = pipeline_git.fast_forward_land(rec, opts)
    assert result.ok, result.detail
    assert _git(repo, "rev-parse", "master") == oid
    assert nested.is_dir()
    assert len(_reports(state)) == 1


def _local_ssh(argv: Sequence[str]) -> CommandResult:
    """The fake remote: run the command SSH would have sent in a local shell."""
    done = subprocess.run(
        argv[-1], shell=True, check=False, capture_output=True, text=True
    )
    return CommandResult(done.returncode, done.stdout, done.stderr)


def _host(repo: Path) -> OffloadHost:
    return OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_root=str(repo / ".worktrees"),
        workspace_retention_hours=0,
    )


def test_offload_cleanup_keeps_nested_workspace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, tree = _repo(tmp_path)
    nested = _nest(tree)
    later = time.time() + 60
    removed = offload_workspace.cleanup_workspaces(
        _host(repo), ssh=_local_ssh, now=later
    )
    assert str(tree) not in removed
    assert nested.is_dir()
    assert capsys.readouterr().err.count("nested repository") == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_offload_cleanup_keeps_unreadable_workspace(tmp_path: Path) -> None:
    repo, tree = _repo(tmp_path)
    closed = tree / "vendor" / "closed"
    closed.mkdir(parents=True)
    closed.chmod(0)
    try:
        removed = offload_workspace.cleanup_workspaces(
            _host(repo), ssh=_local_ssh, now=time.time() + 60
        )
        assert str(tree) not in removed
        assert tree.is_dir()
    finally:
        closed.chmod(0o700)
        shutil.rmtree(Path(tree) / "vendor")


def test_offload_removal_rechecks_for_a_late_nested_repository(tmp_path: Path) -> None:
    repo, tree = _repo(tmp_path)

    def late(argv: Sequence[str]) -> CommandResult:
        done = _local_ssh(argv)
        # The eligibility search stands alone; removal repeats it in one command.
        if "-name .git" in argv[-1] and "worktree remove" not in argv[-1]:
            _ = _nest(tree)
        return done

    with pytest.raises(ValueError, match="could not remove workspace"):
        _ = offload_workspace.cleanup_workspaces(
            _host(repo), ssh=late, now=time.time() + 60
        )
    assert (tree / "vendor" / "lib" / ".git").is_dir()


def test_offload_cleanup_says_when_the_search_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, tree = _repo(tmp_path)

    def no_find(argv: Sequence[str]) -> CommandResult:
        return _local_ssh([argv[-1].replace("find " + str(tree), "no-such-find")])

    removed = offload_workspace.cleanup_workspaces(
        _host(repo), ssh=no_find, now=time.time() + 60
    )
    assert str(tree) not in removed
    assert tree.is_dir()
    err = capsys.readouterr().err
    assert "check for nested repositories failed" in err
    assert "holds a nested repository" not in err


@pytest.mark.parametrize(
    ("marker", "kept"),
    [("empty", False), ("content", True), ("folder", True), ("link", True)],
)
def test_only_an_empty_git_file_is_ignored(
    tmp_path: Path, marker: str, *, kept: bool
) -> None:
    repo, tree = _repo(tmp_path)
    cache = tree / "vendor" / "sdists-v9"
    cache.mkdir(parents=True)
    git_path = cache / ".git"
    if marker == "folder":
        git_path.mkdir()
    elif marker == "link":
        target = cache / "empty"
        _ = target.write_bytes(b"")
        git_path.symlink_to(target)
    else:
        _ = git_path.write_text(
            "gitdir: elsewhere\n" if marker == "content" else "", encoding="utf-8"
        )
    assert cleanup_git.holds_nested_repo(tree) is kept
    removed = offload_workspace.cleanup_workspaces(
        _host(repo), ssh=_local_ssh, now=time.time() + 60
    )
    assert (str(tree) in removed) is not kept
    assert tree.exists() is kept


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_an_unreadable_folder_keeps_a_local_tree(tmp_path: Path) -> None:
    closed = tmp_path / "tree" / "closed"
    closed.mkdir(parents=True)
    closed.chmod(0)
    try:
        assert cleanup_git.holds_nested_repo(tmp_path / "tree")
    finally:
        closed.chmod(0o700)


def test_a_folder_that_vanishes_during_the_walk_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = tmp_path / "tree" / "gone"
    gone.mkdir(parents=True)
    scandir = os.scandir

    def vanishing(path: str) -> object:
        if Path(path) == gone and gone.is_dir():
            gone.rmdir()
            raise FileNotFoundError(path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", vanishing)
    assert not cleanup_git.holds_nested_repo(tmp_path / "tree")


def test_nested_check_imports_first_in_a_fresh_process() -> None:
    scripts = Path(cleanup_git.__file__).parents[1]
    done = subprocess.run(
        [sys.executable, "-c", "import agent_ops.cleanup_git"],
        cwd=scripts,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def _ignored(repo: Path, tree: Path, name: str) -> Path:
    with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as handle:
        _ = handle.write(f"{name}\n")
    path = tree / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("value", encoding="utf-8")
    return path


@pytest.mark.parametrize("dry_run", [True, False])
def test_offload_cleanup_keeps_an_unsaved_ignored_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], dry_run: bool
) -> None:
    repo, tree = _repo(tmp_path)
    secret = _ignored(repo, tree, "secret.env")

    removed = offload_workspace.cleanup_workspaces(
        _host(repo), ssh=_local_ssh, now=time.time() + 60, dry_run=dry_run
    )

    assert str(tree) not in removed
    assert secret.is_file()
    assert "'secret.env'" in capsys.readouterr().err


def test_offload_cleanup_still_removes_a_workspace_holding_only_caches(
    tmp_path: Path,
) -> None:
    repo, tree = _repo(tmp_path)
    _ = _ignored(repo, tree, "__pycache__/a.pyc")

    removed = offload_workspace.cleanup_workspaces(
        _host(repo), ssh=_local_ssh, now=time.time() + 60
    )

    assert str(tree) in removed
    assert not tree.exists()


def test_offload_cleanup_keeps_a_workspace_whose_files_cannot_be_listed(
    tmp_path: Path,
) -> None:
    repo, tree = _repo(tmp_path)

    def no_listing(argv: Sequence[str]) -> CommandResult:
        return _local_ssh([argv[-1].replace("ls-files", "no-such-command")])

    removed = offload_workspace.cleanup_workspaces(
        _host(repo), ssh=no_listing, now=time.time() + 60
    )

    assert str(tree) not in removed
    assert tree.is_dir()
