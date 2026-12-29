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
from agent_ops import briefs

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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> tuple[Path, Path, DispatchWorktree]:
    """Merge a dispatch whose worktree holds the ignored file ``name``."""
    repo, state = tmp_path / "repo", _setup_env(tmp_path, monkeypatch)
    _init_repo(repo, branch="master")
    exclude = repo / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as handle:
        _ = handle.write(f"{name}\n")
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
    assert name in brief.summary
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
