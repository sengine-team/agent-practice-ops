from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from contextlib import chdir
from types import SimpleNamespace
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup,
    cleanup_events,
    cleanup_live,
    cleanup_sessions,
    cleanup_tmp,
    cleanup_tmp_evidence,
    cleanup_tmp_host,
    cleanup_worktrees,
    cli,
    host_config,
    pane_tmp,
    pane_tmp_locks,
    paths,
    runs,
)
from agent_ops.commands import make_runner

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_ORCH = (
    "AGENT_RUNS_UNIT",
    "AGENT_OPS_DISPATCH_ID",
    "AGENT_OPS_MODE",
    "AGENT_RUNS_MODE",
)


def _age(path: Path, days: float = 40) -> None:
    stamp = time.time() - days * 86400.0
    os.utime(path, (stamp, stamp))


def _aged(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _age(path)
    return path


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def _git(repo: Path, *args: str) -> None:
    result = make_runner("git")(["-C", str(repo), *args])
    assert result.returncode == 0, result.stderr


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "README").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-qm", "base")


def _land(repo: Path, name: str) -> Path:
    tree = repo / ".worktrees" / f"dispatch-{name}"
    _git(repo, "worktree", "add", "-b", f"dispatch/{name}", str(tree))
    (tree / "README").write_text(f"{name}\n", encoding="utf-8")
    _git(tree, "add", "README")
    _git(tree, "commit", "-qm", "landed")
    _git(repo, "merge", "--ff-only", f"dispatch/{name}")
    return tree


def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = paths.state_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _orch(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _ORCH:
        monkeypatch.delenv(var, raising=False)


def _sock(path: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock, chdir(path.parent):
        sock.bind(path.name)


def test_host_toml_defaults_overrides_and_invalid(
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
    expected = tmp_path / "config" / "agent-practice" / "host.toml"
    assert host_config.host_config_path() == expected
    path = expected
    path.parent.mkdir(parents=True)
    path.write_text("cleanup = [\n", encoding="utf-8")
    bad = host_config.load_host_config()
    assert bad.state_retention_days == 21.0
    assert bad.fast_tmp == tmp_path / "fast"
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    path.write_text(
        "[cleanup]\nstate_retention_days = 14\n"
        "host_session_retention_days = 28\nhost_sessions = true\n"
        f'[paths]\nfast_tmp = "{tmp_path / "scratch"}"\nprojects = ["{repo}"]\n',
        encoding="utf-8",
    )
    over = host_config.load_host_config()
    assert over.state_retention_days == 14.0
    assert over.host_session_retention_days == 28.0
    assert over.host_sessions is True
    assert over.fast_tmp == tmp_path / "scratch"
    assert over.tmp_root == tmp_path / "scratch" / "agent-ops"
    assert over.projects == (repo,)


def test_state_prune_dry_run_apply_and_keeps_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _state(tmp_path, monkeypatch)
    events = root / "events.jsonl"
    old = time.time() - 40 * 86400.0
    events.write_text(
        json.dumps({"ts": old, "kind": "old"})
        + "\n"
        + json.dumps({"ts": time.time(), "kind": "new"})
        + "\n",
        encoding="utf-8",
    )
    prompt = _aged(root / "prompts" / "old.md", "old prompt\n")
    preview = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=True, apply=False, state_dir=root)
    )
    assert preview.dry_run is True
    assert preview.state_removed >= 1
    assert events.read_text(encoding="utf-8").count("\n") == 2
    assert prompt.exists()
    dispatch = _aged(root / "dispatches" / "d-old.json", "{}\n")
    run_dir = root / "runs" / "r-old"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps({"id": "r-old", "status": "done"}), encoding="utf-8"
    )
    _age(run_dir)
    live = root / "runs" / "r-live"
    live.mkdir()
    (live / "run.json").write_text(
        json.dumps({"id": "r-live", "status": "running"}), encoding="utf-8"
    )
    _age(live)
    missing = root / "runs" / "r-unknown"
    missing.mkdir()
    _age(missing)
    garden = _aged(root / "garden" / "2020-01-01.md", "old digest\n")
    latest = _aged(root / "garden" / "latest.md", "keep\n")
    applied = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=False, apply=True, state_dir=root)
    )
    kept = events.read_text(encoding="utf-8")
    assert applied.dry_run is False
    assert "old" not in kept
    assert "new" in kept
    assert not dispatch.exists()
    assert not run_dir.exists()
    assert live.exists()
    assert missing.exists()
    assert not prompt.exists()
    assert not garden.exists()
    assert latest.exists()


def test_dead_pid_tmp_removed_live_and_huge_kept(tmp_path: Path) -> None:
    root = tmp_path / "fast" / "agent-ops"
    root.mkdir(parents=True)
    dead, live = _dead_pid(), os.getpid()
    dead_dir = root / str(dead)
    dead_dir.mkdir()
    (dead_dir / f"{dead}.lock").write_text(str(dead), encoding="utf-8")
    _sock(dead_dir / f"{dead}.sock")
    live_lock = root / str(live) / f"{live}.lock"
    live_lock.parent.mkdir()
    live_lock.write_text(str(live), encoding="utf-8")
    top_lock = root / f"{dead}.lock"
    top_lock.write_text(str(dead), encoding="utf-8")
    _sock(root / f"{dead}.sock")
    huge = root / f"{10**20}.lock"
    huge.write_text("1", encoding="utf-8")
    preview = cleanup_tmp.clean_dead_tmp(root, dry_run=True)
    assert dead_dir.exists()
    assert preview.removed
    cleanup_tmp.clean_dead_tmp(root, dry_run=False)
    assert not dead_dir.exists()
    assert not top_lock.exists()
    assert not (root / f"{dead}.sock").exists()
    assert live_lock.exists()
    assert huge.exists()


def test_host_tmp_cli_holds_panes_until_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _orch(monkeypatch)
    state = _state(tmp_path, monkeypatch)
    fast = tmp_path / "fast"
    pane = fast / "agent-ops" / "ab1d2f3h"
    session = pane / f"agent-codex-{_dead_pid()}"
    session.mkdir(parents=True)
    lock = session / "ledger.lock"
    _ = lock.touch()
    orphan = pane.parent / "d-20261214-0424-77e2-abc123"
    orphan.mkdir()
    pane_tmp.register("w:p", pane, state_dir=state)
    held = pane_tmp.clean_pane_tmpdirs(
        set(), pane_tmp.TmpCleanOptions(state, pane.parent, now=time.time() + 7200)
    )
    assert set(held.retained) == {pane, orphan}
    assert lock.exists()
    assert pane_tmp.load_registry(state_dir=state) == {"w:p": str(pane)}
    config = tmp_path / "host.toml"
    base = f'[fast_tmp]\npath = "{fast}"\n'
    _ = config.write_text(base, encoding="utf-8")
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(pane.parent))
    scratch = tmp_path / "clean-scratch"
    _ = scratch.write_text('#!/bin/sh\ntest "$1" = --dry-run\n', encoding="utf-8")
    scratch.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    args = ["host-clean", "--config", str(config), "--apply", "--json", "--no-fetch"]
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["tmp"] == []
    assert set(report["tmp_retained"]) == {
        str(pane),
        str(orphan),
    }
    _ = config.write_text(
        base + "[cleanup]\nremove_pane_tmp = true\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        cleanup_tmp, "time", SimpleNamespace(time=lambda: time.time() + 7200)
    )
    monkeypatch.setattr(
        cleanup_live,
        "live_herdr",
        lambda *_: cleanup_live.LiveHerdr((), frozenset(), frozenset()),
    )
    monkeypatch.setattr(pane_tmp_locks, "scan_processes", lambda **_: None)
    assert cli.main(args) == 0
    assert lock.exists()
    assert orphan.is_dir()
    monkeypatch.setattr(cleanup_tmp_evidence, "unreferenced", lambda _: True)
    assert cli.main(args) == 0
    assert not pane.exists()
    assert not orphan.exists()


def test_tmp_guard_keeps_recent_changes_and_untrusted_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, fast = tmp_path / "source", tmp_path / "fast"
    _init_repo(source)
    _git(source, "branch", "-M", "master")
    fast.mkdir()
    clone = fast / "aop.abcd12"
    _git(fast, "clone", "--quiet", "--no-hardlinks", str(source), str(clone))
    monkeypatch.setattr(cleanup_tmp_evidence, "unreferenced", lambda _: True)
    host = host_config.HostConfig(
        fast_tmp=fast, tmp_root=fast / "agent-ops", projects=(source,)
    )
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=False).retained == (clone,)
    monkeypatch.setattr(
        cleanup_tmp_host, "time", SimpleNamespace(time=lambda: time.time() + 7200)
    )
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=True).removed == (clone,)
    path = clone / "README"
    _ = path.write_text("uncommitted\n", encoding="utf-8")
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=False).retained == (clone,)
    _git(clone, "restore", "README")
    _git(source, "update-ref", "-d", "refs/heads/master")
    assert cleanup_tmp_host.clean_host_tmp(host, dry_run=False).retained == (clone,)


def test_strict_tmp_process_evidence(tmp_path: Path) -> None:
    pid = tmp_path / "1"
    (pid / "fd").mkdir(parents=True)
    for name in ("cwd", "root", "exe", "fd/1"):
        (pid / name).symlink_to(tmp_path / name.replace("/", "-"))
    for name, value in (
        ("environ", b"TMPDIR=/td\0TMP=/tt\0TEMP=/te\0AGENT_OPS_TMPDIR=/ta\0"),
        ("cmdline", b"prog\0--data=/arg/file\0"),
        ("maps", b"1-2 r--p 0 00:00 1 /mapped/file\n"),
    ):
        _ = (pid / name).write_bytes(value)
    used = pane_tmp_locks.scan_processes(tmp_path, strict=True)
    assert used is not None
    assert all(used.uses(tmp_path / s) for s in ("cwd", "root", "exe", "fd-1"))
    assert {str(p) for p in used.paths} >= {
        "/td",
        "/tt",
        "/te",
        "/ta",
        "/arg/file",
        "/mapped/file",
    }
    (pid / "maps").unlink()
    assert pane_tmp_locks.scan_processes(tmp_path, strict=True) is None
    assert pane_tmp_locks.scan_processes(tmp_path) is not None


def test_bound_relative_socket_holds_candidate(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock, chdir(candidate):
        sock.bind("live.sock")
        assert not cleanup_tmp_evidence._sockets_clear(candidate)
    assert cleanup_tmp_evidence._sockets_clear(candidate)


def test_worktrees_refuse_dirty_unmerged_active_and_reap_merged(
    tmp_path: Path,
) -> None:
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
    git = make_runner("git")
    preview = cleanup_worktrees.reap_dispatch_worktrees(
        (repo,), apply=False, active_ids=frozenset(), git=git
    )
    refused = cleanup_worktrees.reap_dispatch_worktrees(
        (repo,), apply=True, active_ids=frozenset(), git=git
    )
    assert dirty.exists()
    assert unmerged.exists()
    assert "d-dirty: dirty" in preview.refused
    assert "d-dirty: dirty" in refused.refused
    assert "d-open: unmerged" in refused.refused
    live = _land(repo, "d-live")
    held = cleanup_worktrees.reap_dispatch_worktrees(
        (repo,), apply=True, active_ids=frozenset({"d-live"}), git=git
    )
    assert live.exists()
    assert held.reaped == ()
    _git(repo, "branch", "side")
    merged = _land(repo, "d-merged")
    _git(repo, "checkout", "-q", "side")
    dry = cleanup_worktrees.reap_dispatch_worktrees(
        (repo,), apply=False, active_ids=frozenset(), git=git
    )
    assert merged.exists()
    assert dry.reaped
    applied = cleanup_worktrees.reap_dispatch_worktrees(
        (repo,), apply=True, active_ids=frozenset(), git=git
    )
    branches = git(["-C", str(repo), "branch", "--list", "dispatch/d-merged"])
    assert not merged.exists()
    assert branches.stdout.strip() == ""
    assert applied.reaped


def test_host_sessions_dry_run_apply_and_keep_project_json(tmp_path: Path) -> None:
    home = tmp_path / "home"
    old = home / ".claude" / "projects" / "old.jsonl"
    recent = home / ".claude" / "projects" / "recent.jsonl"
    aged_json = home / ".claude" / "projects" / "keep.json"
    aged_log = home / ".claude" / "logs" / "old.log"
    for path, text in (
        (old, "old\n"),
        (recent, "recent\n"),
        (aged_json, "{}"),
        (aged_log, "old\n"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _age(old)
    _age(aged_json)
    _age(aged_log)
    preview = cleanup_sessions.clean_host_sessions(
        retention_days=30.0, apply=False, home=home
    )
    assert old.exists()
    assert recent.exists()
    assert preview.removed
    cleanup_sessions.clean_host_sessions(retention_days=30.0, apply=True, home=home)
    assert not old.exists()
    assert recent.exists()
    assert aged_json.exists()
    assert not aged_log.exists()


def test_cli_cleanup_preview_apply_and_dry_run_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _orch(monkeypatch)
    root = _state(tmp_path, monkeypatch)
    prompt = _aged(root / "prompts" / "old.md", "old prompt\n")
    assert cli.main(["garden", "--json", "--repos", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["cleanup"]["dry_run"] is True
    assert prompt.exists()
    assert cli.main(["clean", "--keep-done"]) == 0
    assert "cleanup (dry-run)" in capsys.readouterr().out
    garden_args = ["garden", "--apply", "--dry-run", "--json", "--repos", str(tmp_path)]
    assert cli.main(garden_args) == 0
    assert json.loads(capsys.readouterr().out)["cleanup"]["dry_run"] is True
    assert cli.main(["clean", "--keep-done", "--apply", "--dry-run"]) == 0
    assert "cleanup (dry-run)" in capsys.readouterr().out
    assert prompt.exists()
    assert cli.main(["garden", "--apply", "--json", "--repos", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["cleanup"]["dry_run"] is False
    assert not prompt.exists()
    prompt = _aged(root / "prompts" / "old.md", "old prompt\n")
    assert cli.main(["clean", "--keep-done", "--apply"]) == 0
    applied = capsys.readouterr().out
    assert "cleanup:" in applied
    assert "cleanup (dry-run)" not in applied
    assert not prompt.exists()


def test_host_toml_enables_host_sessions_on_garden_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, config_home = tmp_path / "home", tmp_path / "config"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    path = config_home / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True)
    path.write_text("[cleanup]\nhost_sessions = true\n", encoding="utf-8")
    old = _aged(home / ".claude" / "projects" / "old.jsonl", "old\n")
    assert cli.main(["garden", "--apply", "--json", "--repos", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["cleanup"]["host_sessions_removed"] >= 1
    assert not old.exists()


def test_default_tmp_root_ignores_pane_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pane_tmp, shared = tmp_path / "pane", tmp_path / "shared-root"
    monkeypatch.setenv("TMPDIR", str(pane_tmp))
    monkeypatch.setenv("AGENT_OPS_TMP_ROOT", str(shared))
    dead = _dead_pid()
    shared.mkdir()
    lock = shared / f"{dead}.lock"
    lock.write_text(str(dead), encoding="utf-8")
    pane_lock = pane_tmp / "agent-ops" / f"{dead}.lock"
    pane_lock.parent.mkdir(parents=True)
    pane_lock.write_text(str(dead), encoding="utf-8")
    result = cleanup.run_cleanup(cleanup.CleanupOptions(dry_run=False, apply=True))
    assert result.tmp_removed >= 1
    assert not lock.exists()
    assert pane_lock.exists()


def test_active_dispatch_handoff_and_unreadable_store_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _state(tmp_path, monkeypatch)
    dispatch = _aged(root / "dispatches" / "d-live.json", '{"dispatch_id":"d-live"}\n')
    note = _aged(root / "prompts" / "handoff-ovr-sm.md", "keep\n")
    store = {
        "dispatch_id": "d-live",
        "repo": str(tmp_path),
        "worktree": str(tmp_path / "wt"),
        "branch": "dispatch/d-live",
        "base_commit": "abc",
        "created_at": 1.0,
        "status": "active",
    }
    (root / "dispatch-worktrees.json").write_text(json.dumps([store]), encoding="utf-8")
    cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=False, apply=True, state_dir=root)
    )
    assert dispatch.exists()
    assert note.exists()
    (root / "dispatch-worktrees.json").write_bytes(b"\xff")
    repo = tmp_path / "repo"
    _init_repo(repo)
    tree = _land(repo, "d-merged")
    config = tmp_path / "config" / "agent-practice" / "host.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[paths]\nprojects = ["{repo}"]\n', encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert cli.main(["garden", "--json", "--repos", str(tmp_path)]) == 0
    result = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=False, apply=True, state_dir=root)
    )
    assert tree.exists()
    assert "d-merged" not in result.worktrees_reaped


def test_garden_apply_refuses_worker_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d-worker")
    prompt = _aged(_state(tmp_path, monkeypatch) / "prompts" / "old.md", "old\n")
    assert cli.main(["garden", "--apply", "--json", "--repos", str(tmp_path)]) == 1
    assert (
        "worker sessions cannot run orchestration commands" in capsys.readouterr().err
    )
    assert prompt.exists()


def test_events_prune_keeps_concurrent_appends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = paths.events_file()
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"ts": time.time() - 40 * 86400.0, "kind": "old"}) + "\n",
        encoding="utf-8",
    )

    def append() -> None:
        for index in range(40):
            runs.log_event("tick", n=index)

    worker = threading.Thread(target=append)
    worker.start()
    cleanup_events.prune_events(path, time.time() - 86400.0, apply=True)
    worker.join()
    text = path.read_text(encoding="utf-8")
    assert text.count('"kind": "tick"') == 40
    assert "old" not in text
