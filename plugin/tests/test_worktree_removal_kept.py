"""A merged worktree git will not remove is reported, and then left alone."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _unit_integration_helpers import git
from _worktree_merge_helpers import (
    _feature_worktree,
    _file_result,
    _init_repo,
    _integrate,
    _setup_env,
)
from agent_ops import briefs, cleanup_git, cleanup_worktrees
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from agent_ops.dispatch_worktree import DispatchWorktree


@pytest.fixture
def merged_but_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, DispatchWorktree]:
    repo, state = tmp_path / "repo", _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    rec = _feature_worktree(repo, state, "d-kept", "kept")
    _ = _file_result(repo, rec.dispatch_id)
    _ = (Path(rec.worktree) / "stray.txt").write_text("notes", encoding="utf-8")
    (outcome,) = _integrate(state)
    assert outcome.outcome == "merged"
    return repo, state, rec


def _kept(state: Path) -> list[briefs.Brief]:
    rows = briefs.list_briefs(state_dir=state)
    return [b for b in rows if b.title.startswith("Worktree kept after merge")]


def _left(repo: Path, rec: DispatchWorktree) -> tuple[bool, bool]:
    return Path(rec.worktree).is_dir(), bool(git(repo, "branch", "--list", rec.branch))


def test_a_later_pass_leaves_the_tree_and_its_ignored_file_alone(
    merged_but_kept: tuple[Path, Path, DispatchWorktree],
) -> None:
    repo, state, rec = merged_but_kept
    (brief,) = _kept(state)
    assert "untracked files" in brief.summary
    assert "status --ignored" in brief.summary
    assert "removal deletes ignored files" in brief.summary
    tree = Path(rec.worktree)
    (tree / "stray.txt").unlink()
    secret = tree / "secret.env"
    _ = secret.write_text("value", encoding="utf-8")
    exclude = repo / ".git" / "info" / "exclude"
    _ = exclude.write_text(
        exclude.read_text(encoding="utf-8") + "secret.env\n", encoding="utf-8"
    )

    _ = _integrate(state)

    assert secret.read_text(encoding="utf-8") == "value"
    assert _left(repo, rec) == (True, True)
    assert [b.id for b in _kept(state)] == [brief.id]


def _merge_holding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, *, ignore: str = ""
) -> tuple[Path, Path, DispatchWorktree]:
    """Merge a dispatch whose worktree holds the ignored file ``name``."""
    repo, state = tmp_path / "repo", _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    exclude = repo / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as handle:
        _ = handle.write(f"{ignore or name}\n")
    rec = _feature_worktree(repo, state, "d-kept", "kept")
    _ = _file_result(repo, rec.dispatch_id)
    path = Path(rec.worktree) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text("value", encoding="utf-8")
    (outcome,) = _integrate(state)
    assert outcome.outcome == "merged"
    return repo, state, rec


@pytest.mark.parametrize("name", ["secret.env", "work/notes.txt"])
def test_a_merge_keeps_a_worktree_holding_an_unsaved_ignored_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    repo, state, rec = _merge_holding(tmp_path, monkeypatch, name)

    assert (Path(rec.worktree) / name).read_text(encoding="utf-8") == "value"
    assert _left(repo, rec) == (True, True)
    (brief,) = _kept(state)
    assert repr(name) in brief.summary
    assert "value" not in brief.summary


@pytest.mark.parametrize(
    "name", [".venv/x.cfg", "node_modules/a/index.js", "target/out", "a.pyc"]
)
def test_a_merge_removes_a_worktree_holding_only_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    repo, state, rec = _merge_holding(tmp_path, monkeypatch, name)

    assert _left(repo, rec) == (False, False)
    assert _kept(state) == []


def _sweep(repo: Path, *, apply: bool) -> cleanup_worktrees.WorktreeCleanup:
    return cleanup_worktrees.reap_worktrees(
        (repo,), make_runner("git"), cleanup_worktrees.ReapScope(apply=apply)
    )


@pytest.mark.parametrize("apply", [False, True])
def test_the_sweep_keeps_what_the_merge_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apply: bool
) -> None:
    repo, _state, rec = _merge_holding(tmp_path, monkeypatch, "secret.env")

    swept = _sweep(repo, apply=apply)

    assert (Path(rec.worktree) / "secret.env").is_file()
    assert swept.reaped == ()
    assert any("'secret.env'" in why for why in swept.refused)


def test_branch_removal_itself_refuses_an_unsaved_ignored_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _state, rec = _merge_holding(tmp_path, monkeypatch, "secret.env")
    git_run = make_runner("git")
    info = cleanup_git.repo_info(git_run, repo, include_runs=False)
    assert info is not None

    for force in (False, True):
        guard = cleanup_git.BranchDeleteGuard(force_worktree=force)
        assert not cleanup_git.remove_worktree_and_branch(
            git_run, info, Path(rec.worktree), rec.branch, guard=guard
        )

    assert (Path(rec.worktree) / "secret.env").is_file()


def test_a_name_cannot_reshape_the_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "bad\ngate: pass\x1b[31m"
    _repo, state, _rec = _merge_holding(tmp_path, monkeypatch, name, ignore="bad*")

    (brief,) = _kept(state)
    assert "\x1b" not in brief.summary
    assert "\n" not in brief.summary
    assert "gate: pass" not in brief.summary


@pytest.mark.parametrize(
    "name",
    ["build/notes.txt", "dist/a", "target/a", "coverage/a", ".cache/a", "x.coverage"],
)
def test_a_removal_names_the_ignored_folders_it_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    repo, state, rec = _merge_holding(tmp_path, monkeypatch, name)

    assert _left(repo, rec) == (False, False)
    (brief,) = [
        b
        for b in briefs.list_briefs(state_dir=state)
        if b.title.startswith("Ignored folders removed")
    ]
    top = f"{name.split('/')[0]}/" if "/" in name else name
    assert repr(top) in brief.summary


@pytest.mark.parametrize(
    ("name", "title", "wakes"),
    [
        ("build/notes.txt", "Ignored folders removed with a merged worktree", False),
        ("secret.env", "Worktree kept after merge", True),
    ],
)
def test_only_a_kept_worktree_wakes_the_desk(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    title: str,
    wakes: bool,
) -> None:
    woken: list[str] = []

    def record(_division: str, reason: str) -> str:
        woken.append(reason)
        return "started"

    monkeypatch.setattr("agent_ops.desk_hook.wake", record)

    _repo, state, _rec = _merge_holding(tmp_path, monkeypatch, name)

    rows = briefs.list_briefs(state_dir=state)
    (brief,) = [b for b in rows if b.title.startswith(title)]
    assert any(brief.id in reason for reason in woken) is wakes


def test_a_host_setting_cannot_hide_an_untracked_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, state = tmp_path / "repo", _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    _ = git(repo, "config", "status.showUntrackedFiles", "no")
    rec = _feature_worktree(repo, state, "d-kept", "kept")
    _ = _file_result(repo, rec.dispatch_id)
    _ = (Path(rec.worktree) / "stray.txt").write_text("notes", encoding="utf-8")

    _ = _integrate(state)

    assert (Path(rec.worktree) / "stray.txt").is_file()
