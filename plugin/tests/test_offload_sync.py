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
    from collections.abc import Callable, Sequence


def _write_host(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config" / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True)
    _ = path.write_text(body, encoding="utf-8")
    return path


def _ssh_local(
    commands: list[str] | None = None,
) -> Callable[[Sequence[str]], CommandResult]:
    def ssh(argv: Sequence[str]) -> CommandResult:
        cmd = argv[-1]
        if commands is not None:
            commands.append(cmd)
        done = subprocess.run(
            cmd, shell=True, check=False, capture_output=True, text=True
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return ssh


def _warm_clone(tmp_path: Path) -> tuple[Path, Path]:
    origin, warm = tmp_path / "origin.git", tmp_path / "warm"
    origin.mkdir()
    _ = git(origin, "init", "--bare", "-b", "master")
    seed = init_repo(tmp_path)
    _ = git(seed, "branch", "-M", "master")
    _ = git(seed, "remote", "add", "origin", str(origin))
    _ = git(seed, "push", "-u", "origin", "master")
    _ = subprocess.run(
        ["git", "clone", str(origin), str(warm)], check=True, capture_output=True
    )
    _ = git(warm, "config", "user.email", "test@example.com")
    _ = git(warm, "config", "user.name", "Test")
    return origin, warm


def _commit(repo: Path, name: str, body: str) -> str:
    _ = (repo / name).write_text(body, encoding="utf-8")
    _ = git(repo, "add", name)
    _ = git(repo, "commit", "-m", name)
    return git(repo, "rev-parse", "HEAD")


def _host(warm: Path, *, keep: bool = True, sync: bool = True) -> offload.OffloadHost:
    return offload.OffloadHost(
        "desk-a",
        "desk-a.example",
        repo_root=str(warm),
        workspace_root=str(warm / ".worktrees"),
        keep_warm_repos=keep,
        sync_on_dispatch=sync,
    )


def test_warm_repo_flags_and_dispatch_fetch(tmp_path: Path) -> None:
    c = offload.OffloadHost(name="desk-a", ssh_host="a.example")
    assert (c.keep_warm_repos, c.sync_on_dispatch) == (True, True)
    h1 = offload.load_hosts(
        _write_host(
            tmp_path / "d", '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\n'
        )
    )[0]
    assert (h1.keep_warm_repos, h1.sync_on_dispatch) == (True, True)
    h2 = offload.load_hosts(
        _write_host(
            tmp_path / "n",
            '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\nkeep_warm_repos = false\nsync_on_dispatch = false\n',
        )
    )[0]
    assert (h2.keep_warm_repos, h2.sync_on_dispatch) == (False, False)
    _origin, warm = _warm_clone(tmp_path)
    cmds: list[str] = []
    commit = git(warm, "rev-parse", "HEAD")
    cwd = offload.prepare_workspace(_host(warm), "d-warm", commit, ssh=_ssh_local(cmds))
    joined = "\n".join(cmds)
    assert ("fetch --prune" in joined, "worktree add" in joined) == (True, True)
    assert (" clone " in f" {joined} ", Path(cwd).is_dir()) == (False, True)
    assert git(Path(cwd), "rev-parse", "--abbrev-ref", "HEAD") == "dispatch/d-warm"
    cmds.clear()
    _ = offload.prepare_workspace(
        _host(warm, sync=False), "d-skip", commit, ssh=_ssh_local(cmds)
    )
    assert all("fetch --prune" not in cmd for cmd in cmds)


def test_keep_warm_repos_refuses_missing_and_nested_clones(tmp_path: Path) -> None:
    missing, parent = tmp_path / "missing", tmp_path / "parent"
    missing.mkdir()
    parent.mkdir()
    _ = git(parent, "init", "-b", "master")
    nested = parent / "not-a-clone"
    nested.mkdir()
    for folder, did in ((missing, "d-miss"), (nested, "d-nested")):
        with pytest.raises(ValueError, match="warm"):
            _ = offload.prepare_workspace(_host(folder), did, "abc", ssh=_ssh_local())


def test_sync_fast_forwards_clean_master_and_leaves_dirty_worktree(
    tmp_path: Path,
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    host, ssh = _host(warm), _ssh_local()
    dirty = Path(
        offload.prepare_workspace(
            host, "d-live", git(warm, "rev-parse", "HEAD"), ssh=ssh
        )
    )
    _ = (dirty / "scratch.txt").write_text("dirty\n", encoding="utf-8")
    before = git(dirty, "rev-parse", "HEAD")
    latest = _commit(tmp_path / "repo", "next.txt", "next\n")
    _ = git(tmp_path / "repo", "push", "origin", "master")
    assert offload.sync_warm(host, ssh=ssh) == "desk-a"
    assert (
        git(warm, "rev-parse", "HEAD"),
        git(warm, "rev-parse", "--abbrev-ref", "HEAD"),
    ) == (latest, "master")
    assert (dirty / "scratch.txt").read_text(encoding="utf-8") == "dirty\n"
    assert git(dirty, "rev-parse", "HEAD") == before


def test_sync_refuses_dirty_base_and_prefix_sibling(tmp_path: Path) -> None:
    _origin, warm = _warm_clone(tmp_path)
    host = _host(warm)
    before = git(warm, "rev-parse", "HEAD")
    _ = _commit(tmp_path / "repo", "next.txt", "next\n")
    _ = git(tmp_path / "repo", "push", "origin", "master")
    _ = (warm / "dirty.txt").write_text("no\n", encoding="utf-8")
    with pytest.raises(ValueError, match="dirty"):
        _ = offload.sync_warm(host, ssh=_ssh_local())
    assert (git(warm, "rev-parse", "HEAD"), (warm / "dirty.txt").is_file()) == (
        before,
        True,
    )
    (warm / "dirty.txt").unlink()
    sibling_host = offload.OffloadHost(
        "desk-a", "desk-a.example", repo_root=str(warm), workspace_root=f"{warm}2/ws"
    )
    tracked = warm / "2" / "ws" / "scratch.txt"
    tracked.parent.mkdir(parents=True)
    _ = _commit(warm, "2/ws/scratch.txt", "ok\n")
    _ = tracked.write_text("no\n", encoding="utf-8")
    head = git(warm, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="dirty"):
        _ = offload.sync_warm(sibling_host, ssh=_ssh_local())
    assert git(warm, "rev-parse", "HEAD") == head


def test_read_only_dispatch_fetches_the_warm_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_offload

    _origin, warm = _warm_clone(tmp_path)
    cmds: list[str] = []
    host = offload.OffloadHost(
        "desk-a", "desk-a.example", herdr_machine="desk-a-herdr", repo_root=str(warm)
    )
    place = offload.Placement(host, str(warm), "", True)
    ssh = _ssh_local(cmds)
    monkeypatch.setattr("agent_ops.offload_sync.ssh_run", lambda _h, _s, c: ssh([c]))
    monkeypatch.setattr("agent_ops.offload_cleanup.ssh_run", lambda _h, _s, c: ssh([c]))
    monkeypatch.setattr(
        "agent_ops.offload_workspace.ssh_run", lambda _h, _s, c: ssh([c])
    )
    cwd = dispatch_offload.placed_cwd(place, None, warm, ("d-ro", "investigate"))
    assert cwd == warm
    assert any("fetch --prune" in c for c in cmds)
    assert all("worktree add" not in c for c in cmds)


def test_prepare_workspace_ships_unpushed_commits_over_ssh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    seed, pushed, host = tmp_path / "repo", git(warm, "rev-parse", "HEAD"), _host(warm)
    _ = _commit(seed, "u1.txt", "one\n")
    unpushed, prep, ssh = (
        _commit(seed, "u2.txt", "two\n"),
        offload.prepare_workspace,
        _ssh_local(),
    )
    with pytest.raises(ValueError, match="does not have commit"):
        _ = prep(host, "d-no-local", unpushed, ssh=ssh)
    ssh_bin = tmp_path / "bin" / "peer-ssh"
    ssh_bin.parent.mkdir()
    _ = ssh_bin.write_text(
        '#!/bin/sh\nwhile [ "$1" = "-o" ]; do shift 2; done\nshift\nexec sh -c "$*"\n',
        "utf-8",
    )
    ssh_bin.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ssh_bin.parent}:/usr/bin:/bin")
    monkeypatch.setenv("GIT_SSH_COMMAND", "false")
    wt = Path(prep(host, "d-ship", unpushed, ssh=ssh, local_repo=seed))
    assert (git(wt, "rev-parse", "HEAD"), (wt / "u2.txt").read_text("utf-8")) == (
        unpushed,
        "two\n",
    )
    assert (
        git(warm, "rev-parse", "HEAD"),
        git(warm, "for-each-ref", f"refs/offload/{unpushed}"),
    ) == (pushed, "")
    bad = _commit(seed, "u-bad.txt", "bad\n")
    _ = (wt.parent / "dispatch-d-bad").write_text("file\n", "utf-8")
    with pytest.raises(ValueError, match="already exists"):
        _ = prep(host, "d-bad", bad, ssh=ssh, local_repo=seed)
    assert git(warm, "for-each-ref", f"refs/offload/{bad}") == ""
    _ = ssh_bin.write_text("#!/bin/sh\necho push denied >&2\nexit 1\n", "utf-8")
    with pytest.raises(ValueError, match="push denied"):
        _ = prep(
            host, "d-fail", _commit(seed, "u3.txt", "3\n"), ssh=ssh, local_repo=seed
        )


def test_cli_offload_sync_refuses_bad_and_runs_named_or_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = _write_host(
        tmp_path,
        '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\n'
        'repo_root = "/srv/work/app"\nenabled = false\n',
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name, err in (("missing", "unknown"), ("desk-a", "disabled")):
        assert cli.main(["offload", "sync", name]) == 1
        assert err in capsys.readouterr().err
    _ = _write_host(
        tmp_path / "ok",
        '[[offload]]\nname = "desk-a"\nssh_host = "a.example"\nrepo_root = "/srv/work/app"\n'
        '[[offload]]\nname = "desk-b"\nssh_host = "b.example"\nrepo_root = "/srv/work/app"\n',
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "ok" / "config"))
    seen: list[str] = []
    monkeypatch.setattr(
        offload, "sync_warm", lambda h, _s=None: (seen.append(h.name), h.name)[1]
    )
    assert (cli.main(["offload", "sync", "desk-a"]), seen) == (0, ["desk-a"])
    assert "desk-a" in capsys.readouterr().out
    seen.clear()
    assert (cli.main(["offload", "sync"]), seen) == (0, ["desk-a", "desk-b"])


def test_dispatch_fetch_retries_ref_lock_contention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import offload_cleanup

    monkeypatch.setattr(offload_cleanup, "FETCH_PAUSE", 0.0)
    _, warm = _warm_clone(tmp_path)
    real, fetches = _ssh_local(), [0]
    lock = (
        "error: cannot lock ref 'refs/remotes/origin/master': "
        "is at aaa but expected bbb"
    )

    def ssh(argv: Sequence[str]) -> CommandResult:
        if " fetch " in f"{argv[-1]} ":
            fetches[0] += 1
            if fetches[0] < 3:
                return CommandResult(1, "", lock)
        return real(argv)

    _ = offload.prepare_workspace(
        _host(warm), "d-lock", git(warm, "rev-parse", "HEAD"), ssh=ssh
    )
    assert fetches[0] == 3


def test_dispatch_fetch_does_not_retry_other_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import offload_cleanup

    monkeypatch.setattr(offload_cleanup, "FETCH_PAUSE", 0.0)
    calls: list[str] = []

    def ssh(argv: Sequence[str]) -> CommandResult:
        calls.append(argv[-1])
        return CommandResult(128, "", "fatal: could not read from remote")

    host = offload.OffloadHost(name="h", ssh_host="h", repo_root="/r")
    done = offload_cleanup.ssh_fetch(host, ssh, "git -C /r fetch --prune")
    assert done.returncode == 128
    assert len(calls) == 1


def _place(warm: Path) -> offload.Placement:
    return offload.Placement(_host(warm), str(warm), "", True)


def _launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warm: Path, base: str = ""
) -> Path:
    from agent_ops import dispatch_offload, offload_guard

    ssh = _ssh_local()
    monkeypatch.setattr(offload_guard, "master_error", lambda *_a: "")
    for name in (
        "offload_sync",
        "offload_cleanup",
        "offload_workspace",
    ):
        monkeypatch.setattr(f"agent_ops.{name}.ssh_run", lambda _h, _s, c: ssh([c]))
    ids = (f"d-{len(base)}", "build", base)
    return dispatch_offload.placed_cwd(_place(warm), None, tmp_path / "repo", ids)


def test_launch_fast_forwards_stale_warm_master_to_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    seed = tmp_path / "repo"
    landed = _commit(seed, "landed.txt", "x\n")
    _ = git(seed, "push", "origin", "master")
    _ = git(seed, "checkout", "-q", "-b", "feature")
    base = _commit(seed, "feature.txt", "y\n")
    _ = git(seed, "push", "origin", "feature")
    cwd = _launch(tmp_path, monkeypatch, warm, base)
    assert git(cwd, "rev-parse", "HEAD") == base
    assert git(warm, "rev-parse", "master") == landed


@pytest.mark.parametrize("state", ["dirty", "diverged", "not on master"])
def test_launch_refuses_dirty_or_diverged_warm_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    _ = _commit(tmp_path / "repo", "next.txt", "next\n")
    _ = git(tmp_path / "repo", "push", "origin", "master")
    if state == "diverged":
        _ = _commit(warm, "mine.txt", "mine\n")
    elif state == "not on master":
        _ = git(warm, "checkout", "-q", "-b", "topic")
        _ = _commit(warm, "mine.txt", "mine\n")
    else:
        _ = (warm / "mine.txt").write_text("mine\n", encoding="utf-8")
    before = git(warm, "rev-parse", "HEAD")
    with pytest.raises(offload.LaunchRefusedError, match=f"warm clone.*{state}"):
        _ = _launch(tmp_path, monkeypatch, warm)
    assert git(warm, "rev-parse", "HEAD") == before
    assert (warm / "mine.txt").is_file()


@pytest.mark.parametrize("landed", [True, False])
def test_launch_refuses_a_checker_hook_that_cannot_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    seed = tmp_path / "repo"
    if not landed:
        _ = git(seed, "checkout", "-q", "-b", "feature")
    (seed / ".claude").mkdir()
    (seed / "agent_verify").mkdir()
    _ = _commit(seed, "agent_verify/check.py", "pass\n")
    hook = "git show master:agent_verify/check.py"
    base = _commit(seed, ".claude/settings.json", hook)
    _ = git(seed, "push", "origin", "HEAD")
    if landed:
        assert _launch(tmp_path, monkeypatch, warm, base).is_dir()
        return
    with pytest.raises(offload.LaunchRefusedError, match="master:agent_verify"):
        _ = _launch(tmp_path, monkeypatch, warm, base)


def test_refused_launch_does_not_fall_back_to_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_offload

    def refuse(*_a: object) -> Path:
        raise offload.LaunchRefusedError("warm clone is dirty")

    monkeypatch.setattr(dispatch_offload, "placed_cwd", refuse)
    run = _ssh_local()
    with pytest.raises(offload.LaunchRefusedError):
        _ = dispatch_offload.prepare_launch_target(
            _place(tmp_path), (run, run), tmp_path, ("d-x", "review"), ("a", "b")
        )


def test_launch_never_overwrites_an_ignored_file_in_the_warm_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    _ = (warm / ".git" / "info" / "exclude").write_text("local.env\n", "utf-8")
    _ = (warm / "local.env").write_text("mine\n", "utf-8")
    _ = _commit(tmp_path / "repo", "local.env", "theirs\n")
    _ = git(tmp_path / "repo", "push", "origin", "master")
    before = git(warm, "rev-parse", "HEAD")
    with pytest.raises(offload.LaunchRefusedError, match=r"warm clone.*overwritten"):
        _ = _launch(tmp_path, monkeypatch, warm)
    assert git(warm, "rev-parse", "HEAD") == before
    assert (warm / "local.env").read_text("utf-8") == "mine\n"


def _read_only_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warm: Path
) -> Path:
    from agent_ops import dispatch_offload, offload_guard

    ssh = _ssh_local()
    monkeypatch.setattr(offload_guard, "master_error", lambda *_a: "")
    for name in ("offload_sync", "offload_cleanup"):
        monkeypatch.setattr(f"agent_ops.{name}.ssh_run", lambda _h, _s, c: ssh([c]))
    host = offload.OffloadHost("desk-a", "desk-a.example", repo_root=str(warm))
    place = offload.Placement(host, str(warm), "", True)
    ids = ("d-ro", "review")
    return dispatch_offload.placed_cwd(place, None, tmp_path / "repo", ids)


def test_read_only_launch_fast_forwards_the_warm_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    landed = _commit(tmp_path / "repo", "next.txt", "next\n")
    _ = git(tmp_path / "repo", "push", "origin", "master")
    assert _read_only_launch(tmp_path, monkeypatch, warm) == warm
    assert git(warm, "rev-parse", "master") == landed


def test_read_only_launch_refuses_an_unloadable_checker_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _origin, warm = _warm_clone(tmp_path)
    seed = tmp_path / "repo"
    (seed / ".claude").mkdir()
    hook = "git show master:agent_verify/check.py"
    _ = _commit(seed, ".claude/settings.json", hook)
    _ = git(seed, "push", "origin", "master")
    with pytest.raises(offload.LaunchRefusedError, match="master:agent_verify"):
        _ = _read_only_launch(tmp_path, monkeypatch, warm)
