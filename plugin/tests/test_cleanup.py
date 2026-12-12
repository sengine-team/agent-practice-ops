"""Tests for portable host.toml parsing and bounded deterministic cleanup."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from typing import TYPE_CHECKING

from agent_ops import cleanup, cli, host_config, paths
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _age(path: Path, days: float) -> None:
    stamp = time.time() - days * 86400.0
    os.utime(path, (stamp, stamp))


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def _git(repo: Path, *args: str) -> None:
    git = make_runner("git")
    result = git(["-C", str(repo), *args])
    assert result.returncode == 0, result.stderr


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-qm", "base")


def test_missing_host_toml_uses_portable_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "fast"))
    cfg = host_config.load_host_config()
    assert cfg.state_retention_days == 21.0
    assert cfg.host_session_retention_days == 30.0
    assert cfg.host_sessions is False
    assert cfg.fast_tmp == tmp_path / "fast"
    assert cfg.projects == ()
    assert (
        host_config.host_config_path()
        == tmp_path / "config" / "agent-practice" / "host.toml"
    )


def test_host_toml_overrides_retention_tmp_and_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    path = config_home / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True)
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    path.write_text(
        "[cleanup]\n"
        "state_retention_days = 14\n"
        "host_session_retention_days = 28\n"
        "host_sessions = true\n"
        "[paths]\n"
        f'fast_tmp = "{tmp_path / "scratch"}"\n'
        f'projects = ["{repo}"]\n',
        encoding="utf-8",
    )
    cfg = host_config.load_host_config()
    assert cfg.state_retention_days == 14.0
    assert cfg.host_session_retention_days == 28.0
    assert cfg.host_sessions is True
    assert cfg.fast_tmp == tmp_path / "scratch"
    assert cfg.projects == (repo,)


def test_bad_host_toml_keeps_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "fast"))
    path = config_home / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True)
    path.write_text("cleanup = [\n", encoding="utf-8")
    cfg = host_config.load_host_config()
    assert cfg.state_retention_days == 21.0
    assert cfg.fast_tmp == tmp_path / "fast"


def test_dry_run_previews_state_prune_without_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    root = paths.state_dir()
    events = root / "events.jsonl"
    events.parent.mkdir(parents=True)
    old = time.time() - 40 * 86400.0
    events.write_text(
        json.dumps({"ts": old, "kind": "old"})
        + "\n"
        + json.dumps({"ts": time.time(), "kind": "new"})
        + "\n",
        encoding="utf-8",
    )
    prompt = root / "prompts" / "old.md"
    prompt.parent.mkdir()
    prompt.write_text("old prompt\n", encoding="utf-8")
    _age(prompt, 40)
    result = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=True, apply=False, state_dir=root)
    )
    assert result.dry_run is True
    assert result.state_removed >= 1
    assert events.read_text(encoding="utf-8").count("\n") == 2
    assert prompt.exists()


def test_apply_prunes_old_state_and_keeps_recent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    root = paths.state_dir()
    events = root / "events.jsonl"
    events.parent.mkdir(parents=True)
    old = time.time() - 40 * 86400.0
    events.write_text(
        json.dumps({"ts": old, "kind": "old"})
        + "\n"
        + json.dumps({"ts": time.time(), "kind": "new"})
        + "\n",
        encoding="utf-8",
    )
    dispatch = root / "dispatches" / "d-old.json"
    dispatch.parent.mkdir()
    dispatch.write_text("{}\n", encoding="utf-8")
    _age(dispatch, 40)
    run_dir = root / "runs" / "r-old"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps({"id": "r-old", "status": "done"}), encoding="utf-8"
    )
    _age(run_dir, 40)
    live = root / "runs" / "r-live"
    live.mkdir()
    (live / "run.json").write_text(
        json.dumps({"id": "r-live", "status": "running"}), encoding="utf-8"
    )
    _age(live, 40)
    prompt = root / "prompts" / "old.md"
    prompt.parent.mkdir()
    prompt.write_text("old\n", encoding="utf-8")
    _age(prompt, 40)
    garden = root / "garden" / "2020-01-01.md"
    garden.parent.mkdir()
    garden.write_text("old digest\n", encoding="utf-8")
    _age(garden, 40)
    latest = root / "garden" / "latest.md"
    latest.write_text("keep\n", encoding="utf-8")
    _age(latest, 40)
    result = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=False, apply=True, state_dir=root)
    )
    assert result.dry_run is False
    kept = events.read_text(encoding="utf-8")
    assert "old" not in kept
    assert "new" in kept
    assert not dispatch.exists()
    assert not run_dir.exists()
    assert live.exists()
    assert not prompt.exists()
    assert not garden.exists()
    assert latest.exists()


def test_dead_pid_lock_and_socket_are_removed_live_pid_is_kept(
    tmp_path: Path,
) -> None:
    fast = tmp_path / "fast"
    root = fast / "agent-ops"
    root.mkdir(parents=True)
    dead = _dead_pid()
    live = os.getpid()
    dead_dir = root / str(dead)
    dead_dir.mkdir()
    dead_lock = dead_dir / f"{dead}.lock"
    dead_lock.write_text(str(dead), encoding="utf-8")
    sock_path = dead_dir / f"{dead}.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(sock_path))
    sock.close()
    live_dir = root / str(live)
    live_dir.mkdir()
    live_lock = live_dir / f"{live}.lock"
    live_lock.write_text(str(live), encoding="utf-8")
    preview = cleanup.clean_dead_tmp(root, dry_run=True)
    assert dead_dir in preview.removed or dead_lock in preview.removed
    assert dead_dir.exists()
    applied = cleanup.clean_dead_tmp(root, dry_run=False)
    assert not dead_dir.exists()
    assert live_dir.exists()
    assert live_lock.exists()
    assert applied.skipped_live >= 1


def test_unmerged_and_dirty_dispatch_worktrees_are_refused(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    dirty = repo / ".worktrees" / "dispatch-d-dirty"
    unmerged = repo / ".worktrees" / "dispatch-d-open"
    _git(repo, "worktree", "add", "-b", "dispatch/d-dirty", str(dirty))
    _git(repo, "worktree", "add", "-b", "dispatch/d-open", str(unmerged))
    (dirty / "README").write_text("dirty\n", encoding="utf-8")
    (unmerged / "extra").write_text("ahead\n", encoding="utf-8")
    _git(unmerged, "add", "extra")
    _git(unmerged, "commit", "-qm", "unmerged")
    result = cleanup.reap_dispatch_worktrees(
        (repo,),
        apply=True,
        active_ids=frozenset(),
        git=make_runner("git"),
    )
    assert dirty.exists()
    assert unmerged.exists()
    assert "d-dirty" in result.refused or any(
        "dirty" in item for item in result.refused
    )
    assert "d-open" in result.refused or any(
        "unmerged" in item for item in result.refused
    )


def test_merged_clean_inactive_dispatch_worktree_is_reaped(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    tree = repo / ".worktrees" / "dispatch-d-merged"
    _git(repo, "worktree", "add", "-b", "dispatch/d-merged", str(tree))
    (tree / "README").write_text("landed\n", encoding="utf-8")
    _git(tree, "add", "README")
    _git(tree, "commit", "-qm", "landed")
    _git(repo, "merge", "--ff-only", "dispatch/d-merged")
    preview = cleanup.reap_dispatch_worktrees(
        (repo,),
        apply=False,
        active_ids=frozenset(),
        git=make_runner("git"),
    )
    assert tree.exists()
    assert preview.reaped
    applied = cleanup.reap_dispatch_worktrees(
        (repo,),
        apply=True,
        active_ids=frozenset(),
        git=make_runner("git"),
    )
    assert not tree.exists()
    branches = make_runner("git")(
        ["-C", str(repo), "branch", "--list", "dispatch/d-merged"]
    )
    assert branches.stdout.strip() == ""
    assert applied.reaped


def test_active_dispatch_worktree_is_not_reaped(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    tree = repo / ".worktrees" / "dispatch-d-live"
    _git(repo, "worktree", "add", "-b", "dispatch/d-live", str(tree))
    (tree / "README").write_text("landed\n", encoding="utf-8")
    _git(tree, "add", "README")
    _git(tree, "commit", "-qm", "landed")
    _git(repo, "merge", "--ff-only", "dispatch/d-live")
    result = cleanup.reap_dispatch_worktrees(
        (repo,),
        apply=True,
        active_ids=frozenset({"d-live"}),
        git=make_runner("git"),
    )
    assert tree.exists()
    assert result.reaped == ()


def test_host_sessions_stay_dry_run_until_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    old = home / ".claude" / "projects" / "old.jsonl"
    recent = home / ".claude" / "projects" / "recent.jsonl"
    old.parent.mkdir(parents=True)
    old.write_text("old\n", encoding="utf-8")
    recent.write_text("recent\n", encoding="utf-8")
    _age(old, 40)
    preview = cleanup.clean_host_sessions(retention_days=30.0, apply=False, home=home)
    assert old.exists()
    assert recent.exists()
    assert preview.removed
    applied = cleanup.clean_host_sessions(retention_days=30.0, apply=True, home=home)
    assert not old.exists()
    assert recent.exists()
    assert applied.removed


def test_garden_cli_previews_cleanup_until_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    root = paths.state_dir()
    prompt = root / "prompts" / "old.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("old prompt\n", encoding="utf-8")
    _age(prompt, 40)
    assert cli.main(["garden", "--json", "--repos", str(tmp_path)]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["cleanup"]["dry_run"] is True
    assert prompt.exists()
    assert cli.main(["garden", "--apply", "--json", "--repos", str(tmp_path)]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["cleanup"]["dry_run"] is False
    assert not prompt.exists()


def test_clean_cli_previews_cleanup_until_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for var in (
        "AGENT_RUNS_UNIT",
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_MODE",
    ):
        monkeypatch.delenv(var, raising=False)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    root = paths.state_dir()
    prompt = root / "prompts" / "old.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("old prompt\n", encoding="utf-8")
    _age(prompt, 40)
    assert cli.main(["clean", "--keep-done"]) == 0
    preview = capsys.readouterr().out
    assert "cleanup (dry-run)" in preview
    assert prompt.exists()
    assert cli.main(["clean", "--keep-done", "--apply"]) == 0
    applied = capsys.readouterr().out
    assert "cleanup:" in applied
    assert "cleanup (dry-run)" not in applied
    assert not prompt.exists()
