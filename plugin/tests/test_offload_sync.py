"""Tests for warm offload clones, dispatch fetch, and offload sync."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import git, init_repo
from agent_ops import cli, offload
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence


def _write_host(tmp_path: Path, body: str) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True)
    path = folder / "host.toml"
    _ = path.write_text(body, encoding="utf-8")
    return path


def _ssh_local(commands: list[str] | None = None) -> object:
    def ssh(argv: Sequence[str]) -> CommandResult:
        command = argv[-1]
        if commands is not None:
            commands.append(command)
        done = subprocess.run(
            command, shell=True, check=False, capture_output=True, text=True
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return ssh


def _warm_clone(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _ = git(origin, "init", "--bare", "-b", "master")
    seed = init_repo(tmp_path)
    _ = git(seed, "branch", "-M", "master")
    _ = git(seed, "remote", "add", "origin", str(origin))
    _ = git(seed, "push", "-u", "origin", "master")
    warm = tmp_path / "warm"
    clone = ["git", "clone", str(origin), str(warm)]
    _ = subprocess.run(clone, check=True, capture_output=True, text=True)
    _ = git(warm, "config", "user.email", "test@example.com")
    _ = git(warm, "config", "user.name", "Test")
    return origin, warm


def _advance_origin(tmp_path: Path, origin: Path) -> str:
    seed = tmp_path / "repo"
    _ = (seed / "next.txt").write_text("next\n", encoding="utf-8")
    _ = git(seed, "add", "next.txt")
    _ = git(seed, "commit", "-m", "next")
    _ = git(seed, "push", "origin", "master")
    return git(seed, "rev-parse", "HEAD")


def _host(
    warm: Path, *, keep_warm_repos: bool = True, sync_on_dispatch: bool = True
) -> offload.OffloadHost:
    return offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(warm),
        workspace_root=str(warm / ".worktrees"),
        keep_warm_repos=keep_warm_repos,
        sync_on_dispatch=sync_on_dispatch,
    )


def test_warm_repo_flags_default_true_and_parse_false(tmp_path: Path) -> None:
    constructed = offload.OffloadHost(name="desk-a", ssh_host="a.example")
    assert constructed.keep_warm_repos is True
    assert constructed.sync_on_dispatch is True
    path = _write_host(
        tmp_path, '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\n'
    )
    host = offload.load_hosts(path)[0]
    assert host.keep_warm_repos is True
    assert host.sync_on_dispatch is True
    named = _write_host(
        tmp_path / "named",
        '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\n'
        "keep_warm_repos = false\nsync_on_dispatch = false\n",
    )
    parsed = offload.load_hosts(named)[0]
    assert parsed.keep_warm_repos is False
    assert parsed.sync_on_dispatch is False


def test_dispatch_fetches_prune_then_adds_worktree(tmp_path: Path) -> None:
    _origin, warm = _warm_clone(tmp_path)
    commands: list[str] = []
    host = _host(warm)
    commit = git(warm, "rev-parse", "HEAD")
    cwd = offload.prepare_workspace(host, "d-warm", commit, ssh=_ssh_local(commands))
    joined = "\n".join(commands)
    assert "fetch --prune" in joined
    assert "worktree add" in joined
    assert " clone " not in f" {joined} "
    assert Path(cwd).is_dir()
    assert git(Path(cwd), "rev-parse", "--abbrev-ref", "HEAD") == "dispatch/d-warm"


def test_dispatch_skips_fetch_when_sync_on_dispatch_is_false(tmp_path: Path) -> None:
    _origin, warm = _warm_clone(tmp_path)
    commands: list[str] = []
    host = _host(warm, sync_on_dispatch=False)
    commit = git(warm, "rev-parse", "HEAD")
    _ = offload.prepare_workspace(host, "d-skip", commit, ssh=_ssh_local(commands))
    assert all("fetch --prune" not in command for command in commands)


def test_keep_warm_repos_refuses_a_missing_base_clone(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    missing.mkdir()
    host = _host(missing)
    with pytest.raises(ValueError, match="warm"):
        _ = offload.prepare_workspace(host, "d-miss", "abc", ssh=_ssh_local())


def test_keep_warm_repos_refuses_a_nested_path_inside_a_parent_repo(
    tmp_path: Path,
) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    _ = git(parent, "init", "-b", "master")
    nested = parent / "not-a-clone"
    nested.mkdir()
    host = _host(nested)
    with pytest.raises(ValueError, match="warm"):
        _ = offload.prepare_workspace(host, "d-nested", "abc", ssh=_ssh_local())


def test_sync_fast_forwards_clean_master_and_leaves_dirty_worktree(
    tmp_path: Path,
) -> None:
    origin, warm = _warm_clone(tmp_path)
    host = _host(warm)
    ssh = _ssh_local()
    commit = git(warm, "rev-parse", "HEAD")
    dirty = Path(offload.prepare_workspace(host, "d-live", commit, ssh=ssh))
    _ = (dirty / "scratch.txt").write_text("dirty\n", encoding="utf-8")
    before = git(dirty, "rev-parse", "HEAD")
    latest = _advance_origin(tmp_path, origin)
    synced = offload.sync_warm(host, ssh=ssh)
    assert synced == "desk-a"
    assert git(warm, "rev-parse", "HEAD") == latest
    assert git(warm, "rev-parse", "--abbrev-ref", "HEAD") == "master"
    assert (dirty / "scratch.txt").read_text(encoding="utf-8") == "dirty\n"
    assert git(dirty, "rev-parse", "HEAD") == before


def test_sync_refuses_a_dirty_warm_base(tmp_path: Path) -> None:
    origin, warm = _warm_clone(tmp_path)
    host = _host(warm)
    before = git(warm, "rev-parse", "HEAD")
    _ = _advance_origin(tmp_path, origin)
    _ = (warm / "dirty.txt").write_text("no\n", encoding="utf-8")
    with pytest.raises(ValueError, match="dirty"):
        _ = offload.sync_warm(host, ssh=_ssh_local())
    assert git(warm, "rev-parse", "HEAD") == before
    assert (warm / "dirty.txt").is_file()


def test_sync_treats_a_prefix_sibling_workspace_as_outside_the_base(
    tmp_path: Path,
) -> None:
    origin, warm = _warm_clone(tmp_path)
    sibling = Path(f"{warm}2") / "ws"
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(warm),
        workspace_root=str(sibling),
    )
    dirty = warm / "2" / "ws"
    dirty.mkdir(parents=True)
    tracked = dirty / "scratch.txt"
    _ = tracked.write_text("ok\n", encoding="utf-8")
    _ = git(warm, "add", "2/ws/scratch.txt")
    _ = git(warm, "commit", "-m", "tracked prefix path")
    _ = tracked.write_text("no\n", encoding="utf-8")
    before = git(warm, "rev-parse", "HEAD")
    _ = _advance_origin(tmp_path, origin)
    with pytest.raises(ValueError, match="dirty"):
        _ = offload.sync_warm(host, ssh=_ssh_local())
    assert git(warm, "rev-parse", "HEAD") == before


def test_read_only_dispatch_fetches_the_warm_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_offload

    _origin, warm = _warm_clone(tmp_path)
    commands: list[str] = []
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        herdr_machine="desk-a-herdr",
        repo_root=str(warm),
    )
    place = offload.Placement(host, str(warm), "", True)

    def local_ssh(
        _host: offload.OffloadHost, _ssh: object, command: str
    ) -> CommandResult:
        commands.append(command)
        done = subprocess.run(
            command, shell=True, check=False, capture_output=True, text=True
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    monkeypatch.setattr("agent_ops.offload_sync.ssh_run", local_ssh)
    cwd = dispatch_offload.placed_cwd(place, None, warm, ("d-ro", "investigate"))
    assert cwd == warm
    assert any("fetch --prune" in command for command in commands)
    assert all("worktree add" not in command for command in commands)


def test_cli_offload_sync_refuses_unknown_and_disabled_hosts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = _write_host(
        tmp_path,
        '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\n'
        'repo_root = "/srv/work/app"\nenabled = false\n',
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert cli.main(["offload", "sync", "missing"]) == 1
    assert "unknown" in capsys.readouterr().err
    assert cli.main(["offload", "sync", "desk-a"]) == 1
    assert "disabled" in capsys.readouterr().err


def test_cli_offload_sync_named_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = _write_host(
        tmp_path,
        '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\n'
        'repo_root = "/srv/work/app"\n'
        '[[offload]]\nname = "desk-b"\nssh_host = "b.example"\n'
        'repo_root = "/srv/work/app"\n',
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    seen: list[str] = []

    def sync(host: offload.OffloadHost, ssh: object = None) -> str:
        _ = ssh
        seen.append(host.name)
        return host.name

    monkeypatch.setattr(offload, "sync_warm", sync)
    assert cli.main(["offload", "sync", "desk-a"]) == 0
    assert seen == ["desk-a"]
    assert "desk-a" in capsys.readouterr().out
    seen.clear()
    assert cli.main(["offload", "sync"]) == 0
    assert seen == ["desk-a", "desk-b"]
