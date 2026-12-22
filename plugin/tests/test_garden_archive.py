"""Local archive inspection uses only pinned objects."""

from __future__ import annotations

import os
import subprocess
import time
from typing import TYPE_CHECKING

from agent_ops import garden, garden_archive, paths
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_archives(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    _ = git("init", "-b", "master")
    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _ = git("commit", "--allow-empty", "-m", "first")
    _ = git("update-ref", "refs/remotes/origin/master", "HEAD")
    _ = git("update-ref", "refs/archive/done", "HEAD")
    _ = (tmp_path / "candidate").write_text("work")
    _ = git("add", "candidate")
    _ = git("commit", "-m", "second")
    _ = git("update-ref", "refs/archive/open", "HEAD")
    before = git("show-ref")
    grouped: dict[str, list[str]] = {}
    lines = garden_archive.inventory({tmp_path: "division"}, grouped)
    assert lines == grouped["division"]
    assert "1 ancestors, 1 need review" in lines[0]
    assert f"refs/archive/open {git('rev-parse', 'HEAD')}" in lines[1]
    assert git("show-ref") == before
    _ = git("update-ref", "-d", "refs/remotes/origin/master")
    rows = garden_archive.inventory({tmp_path: "division"}, {})
    assert "archive unknown" in rows[1]


class _Repo:
    """A checkout with a tracking ref and commits of a chosen age."""

    def __init__(self, path: Path, branch: str = "master") -> None:
        self.path = path
        self.branch = branch
        path.mkdir(parents=True, exist_ok=True)
        _ = self.git("init", "-q", "-b", branch)
        _ = self.git("config", "user.name", "Test")
        _ = self.git("config", "user.email", "test@example.invalid")
        self.commit("pushed", age=900_000)
        self.push()
        if branch != "master":
            head = f"refs/remotes/origin/{branch}"
            _ = self.git("symbolic-ref", "refs/remotes/origin/HEAD", head)

    def git(self, *args: str, age: int = 0) -> str:
        when = f"{int(time.time()) - age} +0000"
        return subprocess.run(
            ["git", "-C", str(self.path), *args],
            env={**os.environ, "GIT_COMMITTER_DATE": when},
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, message: str, age: int = 0) -> None:
        _ = self.git("commit", "-q", "--allow-empty", "-m", message, age=age)

    def push(self) -> None:
        _ = self.git("update-ref", f"refs/remotes/origin/{self.branch}", "HEAD")


def _row(name: str, branch: str = "master", count: int = 1) -> str:
    return (
        f"unpushed ({name}) {branch} is {count} commits ahead of origin; "
        "oldest unpushed commit is over a day old"
    )


def test_repo_ahead_of_origin_for_an_interval_is_reported(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.commit("fresh")
    assert garden_archive.inventory({tmp_path: "division"}, {}) == []

    _ = repo.git("commit", "-q", "--amend", "--allow-empty", "-m", "old", age=90_000)
    repo.commit("newer")
    grouped: dict[str, list[str]] = {}
    rows = garden_archive.inventory({tmp_path: "division"}, grouped)
    assert rows == [_row(tmp_path.name, count=2)]
    assert grouped == {"division": rows}

    _ = repo.git("config", "agent-ops.localOnly", "true")
    assert garden_archive.inventory({tmp_path: "division"}, {}) == []


def test_scan_says_which_repositories_are_behind_and_which_are_clean(
    tmp_path: Path,
) -> None:
    repo = _Repo(tmp_path)
    repos = {tmp_path: "division"}
    key = str((tmp_path / ".git").resolve())
    repo.commit("old", age=90_000)
    unpushed: dict[str, str | None] = {}
    rows = garden_archive.inventory(repos, {}, unpushed)
    assert rows == [_row(tmp_path.name)]
    assert unpushed == {key: rows[0]}

    repo.push()
    assert garden_archive.inventory(repos, {}, unpushed) == []
    assert unpushed == {key: None}


def test_default_branch_comes_from_origin_head(tmp_path: Path) -> None:
    repo = _Repo(tmp_path, "main")
    repo.commit("old", age=90_000)

    rows = garden_archive.inventory({tmp_path: "division"}, {})

    assert rows == [_row(tmp_path.name, "main")]


def test_archives_are_compared_with_the_default_branch(tmp_path: Path) -> None:
    repo = _Repo(tmp_path, "main")
    _ = repo.git("update-ref", "refs/archive/done", "HEAD")

    [summary] = garden_archive.inventory({tmp_path: "division"}, {})

    assert "local origin/main" in summary
    assert "1 ancestors, 0 need review" in summary


def test_scan_is_bounded_and_local(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    _ = git("init", "-b", "master")
    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _ = git("commit", "--allow-empty", "-m", "first")
    _ = git("update-ref", "refs/remotes/origin/master", "HEAD")
    head = git("rev-parse", "HEAD")
    updates = "".join(f"create refs/archive/{n:03} {head}\n" for n in range(130))
    _ = subprocess.run(
        ["git", "-C", str(tmp_path), "update-ref", "--stdin"],
        input=updates,
        check=True,
        text=True,
    )
    before = git("show-ref")

    rows = garden_archive.inventory({tmp_path: "division"}, {})

    assert "128 ancestors, 0 need review" in rows[0]
    assert rows[1] == f"archive incomplete ({tmp_path.name}) first 128 refs only"
    assert git("show-ref") == before
    assert not (tmp_path / ".git" / "FETCH_HEAD").exists()


def test_scan_never_contacts_a_remote(tmp_path: Path) -> None:
    repo, contacted = tmp_path / "repo", tmp_path / "contacted"

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    _ = subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _ = git("commit", "--allow-empty", "-m", "archived")
    _ = git("update-ref", "refs/archive/open", "HEAD")
    _ = git("checkout", "-q", "--orphan", "other")
    _ = git("commit", "--allow-empty", "-m", "unrelated")
    _ = git("update-ref", "refs/remotes/origin/master", "HEAD")
    missing = git("rev-parse", "HEAD")
    # A partial clone whose ancestry check needs an object only the remote has.
    _ = git("config", "core.repositoryformatversion", "1")
    _ = git("config", "extensions.partialClone", "origin")
    _ = git("remote", "add", "origin", "ssh://unreachable.invalid/repo")
    _ = git("config", "remote.origin.promisor", "true")
    _ = git("config", "core.sshCommand", f"touch {contacted}; false")
    (repo / ".git" / "objects" / missing[:2] / missing[2:]).unlink()

    rows = garden_archive.inventory({repo: "division"}, {})

    assert "archive unknown" in rows[1]
    assert not contacted.exists()


def test_an_unrecovered_archive_row_reaches_the_division_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("STATE", "CONFIG", "DATA"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config = paths.config_file()
    config.parent.mkdir(parents=True)
    _ = config.write_text(
        '[divisions.alpha]\nshort = "a"\nrepo_prefixes = ["alpha-"]\n'
    )
    repo = _Repo(tmp_path / "alpha-repo", "master")
    repo.commit("kept", age=10)
    _ = repo.git("update-ref", "refs/archive/open", "HEAD")
    head = repo.git("rev-parse", "HEAD")
    opts = garden.GardenOptions(repos=(tmp_path / "alpha-repo",), archive_scan=True)

    _ = garden.run_garden(opts, exec_fn=lambda *_a: CommandResult(0))

    digest = (paths.state_dir() / "garden" / "divisions" / "alpha.md").read_text()
    assert f"refs/archive/open {head}" in digest
