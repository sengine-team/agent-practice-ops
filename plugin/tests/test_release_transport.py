"""Exercise the command family using two artifacts and four isolated receivers."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from agent_ops import cli, release_bundle, release_receipts, release_transport

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_four_host_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgSign=false",
                *args,
            ],
            text=True,
        ).strip()

    _ = git("init", "-q", "-b", "master")
    for sub in (".claude-plugin", ".agents/plugins", "plugin/scripts"):
        path = repo / sub
        path.mkdir(parents=True)
        _ = (path / "fixture").write_text("fixture")
    launcher = repo / "plugin/scripts/agent-ops"

    def build(label: str) -> str:
        _ = launcher.write_text(label)
        launcher.chmod(0o755)
        _ = git("add", ".")
        _ = git("commit", "-qm", label)
        _ = git("update-ref", "refs/remotes/origin/master", "HEAD")
        commit = git("rev-parse", "HEAD")
        _ = release_bundle.build(repo, tmp_path / "agent-practices/releases", commit)
        return commit

    first, second = build("a"), build("b")

    def run(action: str, *args: str, host: str = "all") -> int:
        return cli.main(["release", action, "--offline", "--host", host, *args])

    state = tmp_path / "agent-ops/releases/fixture"
    hosts = release_receipts.hosts("all")
    assert run("install", "--release", first, "--delivers", "none") == 1
    assert (
        cli.main(["release", "rollout", "--release", first, "--delivers", "none"]) == 1
    )
    assert (
        cli.main(
            [
                "release",
                "rollout",
                "--offline",
                "--release",
                first,
                "--delivers",
                "none",
            ]
        )
        == 0
    )
    assert release_transport.status(state, hosts, "")["current"] == first
    for commit in (first, second):
        assert run("rehearse", "--release", commit) == 0
        assert run("install", "--release", commit, "--delivers", "none") == 0
        assert run("verify", "--release", commit) == 0
        assert run("drift") == 0
        assert cli.main(["release", "status", "--offline"]) == 0
        assert release_transport.status(state, hosts, "")["current"] == commit
    assert run("verify", "--release", first) == 1
    assert run("rollback", host=hosts[0]) == 1
    assert run("rehearse", "--release", first) == 0
    assert run("rollback", host=hosts[0]) == 0
    assert run("drift") == 1
    assert run("verify", "--release", first, host=hosts[0]) == 0
    assert release_transport.status(state, hosts, "")["current"] is None
    receiver = release_transport.Receiver(state, hosts[1])
    _ = (receiver.root / "current/.local/bin/agent-ops").write_text("changed")
    assert run("verify", "--release", second, host=hosts[1]) == 1
    assert (
        cli.main(
            [
                "release",
                "install",
                "--release",
                second,
                "--host",
                "all",
                "--delivers",
                "none",
            ]
        )
        == 1
    )
