"""Local archive inspection uses only pinned objects."""

from __future__ import annotations

import os
import subprocess
import time
from typing import TYPE_CHECKING

from agent_ops import garden_archive

if TYPE_CHECKING:
    from pathlib import Path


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


def test_repo_ahead_of_origin_for_an_interval_is_reported(tmp_path: Path) -> None:
    def git(*args: str, age: int = 0) -> str:
        when = f"{int(time.time()) - age} +0000"
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            env={**os.environ, "GIT_COMMITTER_DATE": when},
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    _ = git("init", "-b", "master")
    _ = git("config", "user.name", "Test")
    _ = git("config", "user.email", "test@example.invalid")
    _ = git("commit", "--allow-empty", "-m", "pushed", age=900_000)
    _ = git("update-ref", "refs/remotes/origin/master", "HEAD")
    _ = git("commit", "--allow-empty", "-m", "fresh")
    assert garden_archive.inventory({tmp_path: "division"}, {}) == []

    _ = git("commit", "--amend", "--allow-empty", "-m", "old", age=90_000)
    _ = git("commit", "--allow-empty", "-m", "newer")
    grouped: dict[str, list[str]] = {}
    [row] = garden_archive.inventory({tmp_path: "division"}, grouped)
    assert row == f"unpushed ({tmp_path.name}) master is 2 commits ahead for over a day"
    assert grouped == {"division": [row]}

    _ = git("config", "agent-ops.localOnly", "true")
    assert garden_archive.inventory({tmp_path: "division"}, {}) == []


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
