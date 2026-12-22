"""Tests for the Builds-owned CodeGraph entry point in Agent Ops."""

from __future__ import annotations

import os
import stat
import subprocess
from typing import TYPE_CHECKING

from agent_ops import cli, codegraph_cli

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _git_repo(path: Path) -> Path:
    _ = subprocess.run(("git", "init", "-q", str(path)), check=True)
    return path.resolve()


def _helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    helper = bin_dir / "build-codegraph"
    helper.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$@"\nexit "${BUILD_CODEGRAPH_CODE:-0}"\n',
        encoding="utf-8",
    )
    helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def test_explore_resolves_the_worktree_and_preserves_query(
    capfd: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _git_repo(tmp_path / "repo")
    child = repo / "src"
    child.mkdir()
    _helper(tmp_path, monkeypatch)

    code = cli.main(("codegraph", "explore", "resolve", "repository"), cwd=str(child))

    out, err = capfd.readouterr()
    assert code == 0
    assert out.splitlines() == ["explore", str(repo), "resolve repository"]
    assert err == ""


def test_repo_flag_selects_another_worktree(
    capfd: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _git_repo(tmp_path / "current")
    selected = _git_repo(tmp_path / "selected")
    _helper(tmp_path, monkeypatch)

    code = cli.main(("codegraph", "status", "--repo", str(selected)), cwd=str(current))

    out, err = capfd.readouterr()
    assert code == 0
    assert out.splitlines() == ["status", str(selected)]
    assert err == ""


def test_inherited_git_context_does_not_change_the_resolved_worktree(
    capfd: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _git_repo(tmp_path / "repo")
    _helper(tmp_path, monkeypatch)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        monkeypatch.setenv(key, str(tmp_path / "wrong"))

    code = cli.main(("codegraph", "status"), cwd=str(repo))

    out, err = capfd.readouterr()
    assert code == 0
    assert out.splitlines() == ["status", str(repo)]
    assert err == ""


def test_non_worktree_is_rejected(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code = cli.main(("codegraph", "status"), cwd=str(tmp_path))

    _out, err = capsys.readouterr()
    assert code == 2
    assert f"CodeGraph requires a Git worktree: {tmp_path}" in err


def test_missing_builds_helper_is_actionable(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _git_repo(tmp_path / "repo")
    monkeypatch.setattr(codegraph_cli.shutil, "which", lambda _name: None)

    code = cli.main(("codegraph", "status"), cwd=str(repo))

    _out, err = capsys.readouterr()
    assert code == 127
    assert "Install Agent Practice Builds with CodeGraph support." in err


def test_builds_exit_code_is_preserved(
    capfd: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _git_repo(tmp_path / "repo")
    _helper(tmp_path, monkeypatch)
    monkeypatch.setenv("BUILD_CODEGRAPH_CODE", "73")

    code = cli.main(("codegraph", "sync"), cwd=str(repo))

    out, err = capfd.readouterr()
    assert code == 73
    assert out.splitlines() == ["sync", str(repo)]
    assert err == ""
