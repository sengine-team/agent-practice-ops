from __future__ import annotations

import json
import os
import shutil
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    cleanup_tmp,
    cleanup_tmp_evidence,
    cleanup_tmp_host,
    cli,
    host_clean,
    host_config,
    offload_cleanup,
)
from agent_ops.commands import CommandResult, make_runner
from agent_ops.offload_host import OffloadHost

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


_OLD = time.time() - 400 * 3600.0
_GIT = make_runner("git")


def _git(repo: Path, *args: str) -> str:
    done = _GIT(["-C", str(repo), *args])
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _clone(warm: Path, name: str = "proj") -> Path:
    repo = warm / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-qm", "base")
    return repo


def _workspace(repo: Path, root: Path, did: str, *, old: bool = True) -> Path:
    path = root / f"dispatch-{did}"
    _git(repo, "worktree", "add", "-q", "-B", f"dispatch/{did}", str(path), "master")
    if old:
        os.utime(path, (_OLD, _OLD))
    return path


def _commit(path: Path, name: str) -> str:
    (path / name).write_text(name, encoding="utf-8")
    _git(path, "add", name)
    _git(path, "commit", "-qm", name)
    return _git(path, "rev-parse", "HEAD")


def _no_herdr(_args: Sequence[str]) -> CommandResult:
    return CommandResult(127, "", "herdr blocked")


def _runners(
    herdr: object = _no_herdr, cwds: tuple[Path, ...] | None = ()
) -> host_clean.HostCleanRunners:
    assert callable(herdr)
    return host_clean.HostCleanRunners(_GIT, herdr, None, lambda: cwds)


def _setup(tmp_path: Path) -> tuple[Path, Path, host_clean.HostCleanConfig]:
    warm, root = tmp_path / "Work", tmp_path / "offload"
    root.mkdir()
    repo = _clone(warm)
    cfg = host_clean.HostCleanConfig(warm_root=warm, workspace_roots=(root,))
    return repo, root, cfg


def test_load_config_reads_table_and_defaults(tmp_path: Path) -> None:
    path = tmp_path / "host.toml"
    assert host_clean.load_config(path) == host_clean.HostCleanConfig()
    path.write_text(
        '[host_clean]\nwarm_root = "/w"\nworkspace_roots = ["/a", "/b"]\n'
        "workspace_retention_hours = 48\n",
        encoding="utf-8",
    )
    cfg = host_clean.load_config(path)
    assert str(cfg.warm_root) == "/w"
    assert [str(p) for p in cfg.workspace_roots] == ["/a", "/b"]
    assert cfg.retention_hours == 48.0


def test_unconfigured_host_does_nothing() -> None:
    rep = host_clean.run_host_clean(host_clean.HostCleanConfig(), _runners())
    assert (rep.removed, rep.kept, rep.branches, rep.errors) == ([], [], [], [])


def test_removes_only_clean_merged_expired_idle_workspaces(tmp_path: Path) -> None:
    repo, root, cfg = _setup(tmp_path)
    gone = _workspace(repo, root, "merged")
    dirty = _workspace(repo, root, "dirty")
    (dirty / "new.txt").write_text("x", encoding="utf-8")
    unmerged = _workspace(repo, root, "unmerged")
    _ = _commit(unmerged, "work.txt")
    os.utime(unmerged, (_OLD, _OLD))
    young = _workspace(repo, root, "young", old=False)
    busy = _workspace(repo, root, "busy")
    rep = host_clean.run_host_clean(cfg, _runners(cwds=(busy / "sub",)), dry_run=False)
    assert rep.removed == [f"{gone} (proj)"]
    assert not gone.exists()
    assert "dispatch/merged" not in _git(repo, "branch", "--list", "dispatch/*")
    kept = "\n".join(rep.kept)
    for path, why in (
        (dirty, "dirty"),
        (unmerged, "unmerged"),
        (young, "younger than 336h"),
        (busy, "in use by a process"),
    ):
        assert f"{path}: {why}" in kept
        assert path.is_dir()
    assert rep.errors == []


def test_origin_master_counts_as_merged(tmp_path: Path) -> None:
    repo, root, cfg = _setup(tmp_path)
    path = _workspace(repo, root, "landed")
    head = _commit(path, "landed.txt")
    os.utime(path, (_OLD, _OLD))
    _git(repo, "update-ref", "refs/remotes/origin/master", head)
    rep = host_clean.run_host_clean(cfg, _runners(), dry_run=False)
    assert rep.removed == [f"{path} (proj)"]
    assert _git(repo, "branch", "--list", "dispatch/landed") == ""


def test_origin_merge_keeps_active_dispatch_and_live_run_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _, cfg = _setup(tmp_path)
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(state))
    (state / "runs" / "r-live").mkdir(parents=True)
    _git(repo, "checkout", "--detach")
    head = _commit(repo, "landed.txt")
    _git(repo, "update-ref", "refs/remotes/origin/master", head)
    for branch in ("dispatch/d-active", "dispatch/d-landed", "run/r-live/task"):
        _git(repo, "branch", branch, head)
    (state / "dispatch-worktrees.json").write_text(
        '[{"dispatch_id":"d-active","status":"active"}]', encoding="utf-8"
    )
    rep = host_clean.run_host_clean(cfg, _runners(), dry_run=False)
    assert rep.branches == ["proj: dispatch/d-landed"]
    assert _git(repo, "branch", "--list", "dispatch/*", "run/*").split() == [
        "dispatch/d-active",
        "run/r-live/task",
    ]


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    repo, root, cfg = _setup(tmp_path)
    path = _workspace(repo, root, "merged")
    _git(repo, "branch", "dispatch/leftover", "master")
    rep = host_clean.run_host_clean(cfg, _runners())
    assert rep.removed == [f"{path} (proj)"]
    assert rep.branches == ["proj: dispatch/leftover"]
    assert path.is_dir()
    assert "dispatch/leftover" in _git(repo, "branch", "--list", "dispatch/*")


def test_leftover_branches_and_stale_records(tmp_path: Path) -> None:
    repo, root, cfg = _setup(tmp_path)
    _git(repo, "branch", "dispatch/leftover", "master")
    side = _workspace(repo, root, "side")
    _ = _commit(side, "side.txt")
    _git(repo, "worktree", "remove", str(side))
    stale = _workspace(repo, tmp_path / "elsewhere", "stale", old=False)
    shutil.rmtree(stale)
    rep = host_clean.run_host_clean(cfg, _runners(), dry_run=False)
    left = _git(repo, "branch", "--list", "dispatch/*")
    assert "dispatch/leftover" not in left
    assert "dispatch/stale" not in left
    assert "dispatch/side" in left
    assert rep.pruned == ["proj: 1 stale record(s)"]
    assert "stale" not in _git(repo, "worktree", "list")


def test_workspace_outside_warm_root_is_kept(tmp_path: Path) -> None:
    _, root, cfg = _setup(tmp_path)
    stray = _clone(tmp_path / "other", "stray")
    path = _workspace(stray, root, "stray")
    rep = host_clean.run_host_clean(cfg, _runners(), dry_run=False)
    assert rep.kept == [f"{path}: not a worktree of a warm clone"]
    assert path.is_dir()


def test_closes_agentless_panes_only_in_removable_or_missing_workspaces(
    tmp_path: Path,
) -> None:
    repo, root, cfg = _setup(tmp_path)
    ready = _workspace(repo, root, "ready")
    young = _workspace(repo, root, "young", old=False)
    rows = [
        {"pane_id": "p1", "agent_status": "unknown", "cwd": str(ready)},
        {"pane_id": "p2", "agent": "claude", "agent_status": "idle", "cwd": str(ready)},
        {"pane_id": "p3", "agent_status": "exited", "cwd": str(young)},
        {"pane_id": "p4", "agent_status": "", "cwd": str(root / "dispatch-gone/x")},
        {"pane_id": "p5", "agent_status": "", "cwd": str(ready), "focused": True},
        {"pane_id": "p6", "agent_status": "", "cwd": str(tmp_path)},
        {"pane_id": "p7", "cwd": str(root / "dispatch-gone")},
        {"pane_id": "p8", "cwd": str(root / "dispatch-gone")},
        {"pane_id": "p9", "cwd": str(root / "dispatch-gone")},
    ]
    closed: list[str] = []

    def herdr(args: Sequence[str]) -> CommandResult:
        if list(args[:2]) == ["pane", "close"]:
            closed.append(args[2])
            return CommandResult(0)
        if list(args[:2]) == ["agent", "list"]:
            return CommandResult(0, '{"result":{"agents":[{"pane_id":"p7"}]}}')
        if list(args[:2]) == ["pane", "process-info"]:
            if args[-1] == "p9":
                return CommandResult(1)
            procs = [{"pid": 2, "argv": ["pytest"]}] if args[-1] == "p8" else []
            return CommandResult(
                0,
                json.dumps(
                    {"result": {"process_info": {"foreground_processes": procs}}}
                ),
            )
        return CommandResult(0, json.dumps({"result": {"panes": rows}}))

    rep = host_clean.run_host_clean(cfg, _runners(herdr), dry_run=False)
    assert closed == ["p1", "p4"]
    assert [p.split()[0] for p in rep.panes] == ["p1", "p4"]
    assert not ready.exists()


def test_cli_previews_and_refuses_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, root, _ = _setup(tmp_path)
    path = _workspace(repo, root, "merged")
    config = tmp_path / "host.toml"
    config.write_text(
        f'[host_clean]\nwarm_root = "{tmp_path / "Work"}"\n'
        f'workspace_roots = ["{root}"]\n',
        encoding="utf-8",
    )
    base = ["host-clean", "--config", str(config), "--no-fetch", "--no-scratch"]
    assert cli.main([*base, "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["removed"] == [f"{path} (proj)"]
    assert body["dry_run"] is True
    assert path.is_dir()
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-x")
    assert cli.main(base) == 1
    monkeypatch.delenv("AGENT_OPS_DISPATCH_ID")
    assert cli.main([*base, "--apply"]) == 0
    assert "removed 1 workspace(s)" in capsys.readouterr().out
    assert not path.exists()


def test_cli_refuses_scratch_that_holds_a_workspace_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, root, _ = _setup(tmp_path)
    config = tmp_path / "host.toml"
    config.write_text(
        f'[disk_scratch]\npath = "{tmp_path}"\n\n[host_clean]\n'
        f'warm_root = "{tmp_path / "Work"}"\nworkspace_roots = ["{root}"]\n',
        encoding="utf-8",
    )
    argv = ["host-clean", "--config", str(config), "--no-fetch", "--apply"]
    assert cli.main(argv) == 1
    assert "holds a workspace root; clean-scratch skipped" in capsys.readouterr().err
    assert root.is_dir()


def test_cli_scratch_forwards_dry_run_or_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "host.toml"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(tmp_path / "empty-tmp"))
    log = tmp_path / "scratch.log"
    scratch = tmp_path / "clean-scratch"
    scratch.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\necho "ran $1"\n',
        encoding="utf-8",
    )
    scratch.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    assert cli.main(["host-clean", "--config", str(config), "--no-fetch"]) == 0
    preview_out = capsys.readouterr().out
    assert "clean-scratch: ran --dry-run" in preview_out
    assert (
        cli.main(["host-clean", "--config", str(config), "--no-fetch", "--apply"]) == 0
    )
    apply_out = capsys.readouterr().out
    assert "clean-scratch: ran --apply" in apply_out
    assert "preview only" not in apply_out
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"--dry-run --config {config}",
        f"--apply --config {config}",
    ]


def test_cli_light_skips_workspaces_fetch_and_scratch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, root, _ = _setup(tmp_path)
    ws = _workspace(repo, root, "merged")
    tmp_root = tmp_path / "agent-ops"
    tmp_root.mkdir()
    dead_lock = tmp_root / "99999999.lock"
    dead_lock.write_text("", encoding="utf-8")
    config = tmp_path / "host.toml"
    config.write_text(
        f'[host_clean]\nwarm_root = "{tmp_path / "Work"}"\n'
        f'workspace_roots = ["{root}"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(tmp_root))
    scratch = tmp_path / "clean-scratch"
    scratch.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    scratch.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    def _forbid(*_args: object, **_kwargs: object) -> None:
        msg = "light mode must not scan workspaces or fetch"
        raise AssertionError(msg)

    monkeypatch.setattr(host_clean, "run_host_clean", _forbid)
    monkeypatch.setattr(host_clean, "default_runners", _forbid)
    base = ["host-clean", "--light", "--config", str(config), "--json"]
    assert cli.main(base) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["dry_run"] is True
    assert preview["removed"] == []
    assert preview["scratch"] == []
    assert preview["tmp"] == [str(dead_lock)]
    assert dead_lock.exists()
    assert cli.main([*base, "--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["dry_run"] is False
    assert applied["tmp"] == [str(dead_lock)]
    assert not dead_lock.exists()
    assert ws.is_dir()


def test_host_tmp_cleans_only_old_unreferenced_dead_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dead, live, referenced = (
        tmp_path / f"agent-codex-{pid}" for pid in range(5000, 5003)
    )
    for path in (dead, live, referenced):
        path.mkdir()
    aged = time.time() + 7200
    monkeypatch.setattr(cleanup_tmp, "pid_alive", lambda pid: pid == 5001)
    monkeypatch.setattr(cleanup_tmp_evidence, "unreferenced", lambda p: p != referenced)
    cfg = host_config.HostConfig(
        fast_tmp=tmp_path, tmp_root=tmp_path / "agent-ops", remove_pane_tmp=True
    )
    assert cleanup_tmp_host.clean_host_tmp(cfg, dry_run=True).removed == ()
    monkeypatch.setattr(cleanup_tmp_host, "time", SimpleNamespace(time=lambda: aged))
    assert cleanup_tmp_host.clean_host_tmp(cfg, dry_run=True).removed == (dead,)
    assert dead.is_dir()
    assert cleanup_tmp_host.clean_host_tmp(cfg, dry_run=False).removed == (dead,)
    assert live.is_dir()
    assert referenced.is_dir()


def test_offload_prefers_master_and_keeps_branches_checked_out_elsewhere(
    tmp_path: Path,
) -> None:
    repo = _clone(tmp_path)
    _git(repo, "branch", "main")
    _ = _commit(repo, "landed")
    _git(repo, "branch", "dispatch/landed", "master")
    elsewhere = _workspace(repo, tmp_path / "elsewhere", "checked-out")
    host = OffloadHost(
        name="fixture",
        ssh_host="fixture",
        repo_root=str(repo),
        workspace_root=str(tmp_path / "offload"),
    )
    shell = make_runner("sh")

    def ssh(args: Sequence[str]) -> CommandResult:
        return shell(["-c", args[-1]])

    assert offload_cleanup.leftover_branches(host, ssh, False) == ("dispatch/landed",)
    assert _git(elsewhere, "branch", "--show-current") == "dispatch/checked-out"


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_unsaved_ignored_file_keeps_a_workspace(
    tmp_path: Path, dry_run: bool
) -> None:
    repo, root, cfg = _setup(tmp_path)
    with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as handle:
        _ = handle.write("secret.env\nbuild/\n")
    kept = _workspace(repo, root, "secret")
    _ = (kept / "secret.env").write_text("value", encoding="utf-8")
    built = _workspace(repo, root, "built")
    (built / "build").mkdir()
    _ = (built / "build" / "notes.txt").write_text("x", encoding="utf-8")
    for tree in (kept, built):
        os.utime(tree, (_OLD, _OLD))

    rep = host_clean.run_host_clean(cfg, _runners(), dry_run=dry_run)

    assert (kept / "secret.env").is_file()
    assert any(str(kept) in why and "'secret.env'" in why for why in rep.kept)
    assert rep.removed == [f"{built} (proj; ignored files in 'build/' go with it)"]


def test_a_host_setting_cannot_hide_an_untracked_file_from_removal(
    tmp_path: Path,
) -> None:
    repo, root, cfg = _setup(tmp_path)
    _ = _git(repo, "config", "status.showUntrackedFiles", "no")
    tree = _workspace(repo, root, "stray")
    _ = (tree / "stray.txt").write_text("x", encoding="utf-8")
    os.utime(tree, (_OLD, _OLD))

    _ = host_clean.run_host_clean(cfg, _runners(), dry_run=False)

    assert (tree / "stray.txt").is_file()
