"""``agent-ops verify --full`` records the check the installer requires."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from _unit_integration_helpers import git
from agent_ops import cli, verification_merge_checks
from agent_ops.verification_release import require_full
from agent_ops.verification_scratch import Scratch
from agent_ops.verification_scratch import command as real_command

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_POLICY = "version = 1\nenabled = true\n"


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("BUILD_SCRATCH_ROOT", str(tmp_path / "scratch"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _ = git(repo, "init", "-q", "-b", "master")
    _ = (repo / "agent-ops-verification.toml").write_text(_POLICY, encoding="utf-8")
    _ = git(repo, "add", ".")
    _ = git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )

    def fake(args: Sequence[str], scratch: Scratch, limit: int) -> tuple[int, str, str]:
        if list(args) == ["just", "ci"]:
            return status, "ci output\n", ""
        if args[0] == "git":
            return real_command(list(args), scratch, limit)
        return 0, "", ""

    monkeypatch.setattr(verification_merge_checks, "command", fake)
    return repo


@pytest.mark.parametrize("status", [0, 3])
def test_verify_full_records_the_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    repo = _repo(tmp_path, monkeypatch, status)
    head = git(repo, "rev-parse", "HEAD")

    code = cli.main(["verify", "--full", "--repo", str(repo)])

    out = capsys.readouterr().out
    assert code == int(status != 0)
    assert ("passed" if status == 0 else "failed") in out
    assert f"{head}-ci-" in out
    if status == 0:
        assert require_full(repo, head)
    else:
        with pytest.raises(ValueError, match="failed"):
            _ = require_full(repo, head)


@pytest.mark.parametrize("name", ["agent-ops-verification.toml", "untracked.txt"])
def test_verify_full_refuses_a_dirty_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    repo = _repo(tmp_path, monkeypatch, 0)
    head = git(repo, "rev-parse", "HEAD")
    with (repo / name).open("a", encoding="utf-8") as handle:
        _ = handle.write("# edit\n")

    assert cli.main(["verify", "--full", "--repo", str(repo)]) == 2

    assert "clean" in capsys.readouterr().err
    with pytest.raises(ValueError, match="Missing full"):
        _ = require_full(repo, head)


@pytest.mark.parametrize(
    "extra",
    [
        ["--candidate", "HEAD"],
        ["--base", "HEAD~1"],
        ["--target", "HEAD"],
        ["--run"],
        ["--json"],
    ],
)
def test_verify_full_rejects_diff_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    repo = _repo(tmp_path, monkeypatch, 0)
    head = git(repo, "rev-parse", "HEAD")

    assert cli.main(["verify", "--full", "--repo", str(repo), *extra]) == 2

    assert extra[0] in capsys.readouterr().err
    with pytest.raises(ValueError, match="Missing full"):
        _ = require_full(repo, head)


def test_scratch_env_preserves_host_mise_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MISE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("MISE_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "host-data"))
    scratch = Scratch(
        tmp_path / "root", tmp_path / "root/checkout", tmp_path / "root/home"
    )

    env = scratch.env()

    assert env["HOME"] == str(scratch.home)
    assert env["XDG_CONFIG_HOME"] == str(scratch.home / ".config")
    assert env["MISE_CONFIG_DIR"] == str(tmp_path / "host-config" / "mise")
    assert env["MISE_DATA_DIR"] == str(tmp_path / "host-data" / "mise")

    monkeypatch.setenv("MISE_CONFIG_DIR", str(tmp_path / "custom-mise-config"))
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "custom-mise-data"))

    custom_env = scratch.env()

    assert custom_env["MISE_CONFIG_DIR"] == str(tmp_path / "custom-mise-config")
    assert custom_env["MISE_DATA_DIR"] == str(tmp_path / "custom-mise-data")
