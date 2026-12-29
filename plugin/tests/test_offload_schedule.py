"""Tests for offload scheduling, estimates, and remote workspace lifecycle."""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr as _fake_herdr
from _dispatch_helpers import git, init_repo
from agent_ops import cli, dispatch_worker, offload
from agent_ops.commands import CommandResult

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_HOST_TOML = """\
[offload_policy]
strategy = "least_loaded"

[[offload]]
name = "desk-a"
ssh_host = "desk-a.example"
herdr_machine = "desk-a-herdr"
cpu_cores = 16
ram_gb = 64
has_gpu = true
max_cpu_pct = 95
max_ram_pct = 90
workload_classes = ["build", "ci", "fuzz", "gpu", "investigate", "review", "garden"]
max_concurrent_workers = 2
repo_root = "/srv/work/app"
workspace_root = "/srv/work/app/.worktrees"
workspace_retention_hours = 24
workspace_max_gb = 20

[[offload]]
name = "small-ram"
ssh_host = "small-ram.example"
herdr_machine = "small-ram-herdr"
cpu_cores = 4
ram_gb = 8
max_cpu_pct = 50
max_ram_pct = 60
workload_classes = ["investigate", "review", "docs", "triage"]
repo_root = "/srv/work/app"
"""


def _write_host(tmp_path: Path, body: str = _HOST_TOML) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True)
    path = folder / "host.toml"
    _ = path.write_text(body, encoding="utf-8")
    return path


def _local(repo: Path) -> offload.OffloadHost:
    return replace(offload.local_host(repo), ram_gb=128, has_gpu=True)


def _probe(cpu: float, ram: float, workers: int = 0) -> offload.ProbeResult:
    return offload.ProbeResult(True, cpu, ram, workers, "")


def _herdr(
    inner: Callable[[Sequence[str]], CommandResult],
) -> Callable[[Sequence[str]], CommandResult]:
    def herdr(argv: Sequence[str]) -> CommandResult:
        args = list(argv)
        return inner(args[2:] if args[:1] == ["--machine"] else args)

    return herdr


def _stub_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offload, "prepare_warm", lambda host, *_a, **_k: host.repo_root)
    monkeypatch.setattr(
        offload,
        "prepare_workspace",
        lambda host, did, *_a, **_k: f"{host.workspace_root}/dispatch-{did}",
    )
    monkeypatch.setattr(offload, "require_hook", lambda *_a, **_k: None)
    monkeypatch.setattr("agent_ops.offload_local.sync_landed", lambda *_a: None)


def test_policy_defaults_and_workspace_fields(tmp_path: Path) -> None:
    path = _write_host(tmp_path, '[[offload]]\nname = "desk-a"\nssh_host = "a"\n')
    policy = offload.load_policy(path)
    assert policy.strategy == "least_loaded"
    host = offload.load_hosts(path)[0]
    assert host.workspace_root == ""
    assert host.workspace_retention_hours == 24
    assert host.workspace_max_gb is None
    named = offload.load_hosts(_write_host(tmp_path / "named"))[0]
    assert named.workspace_root == "/srv/work/app/.worktrees"
    assert named.workspace_retention_hours == 24
    assert named.workspace_max_gb == 20
    bad = _write_host(tmp_path / "bad", '[offload_policy]\nstrategy = "spread"\n')
    reserved = _write_host(
        tmp_path / "reserved", '[[offload]]\nname = "local"\nssh_host = "a"\n'
    )
    with pytest.raises(ValueError, match="strategy"):
        _ = offload.load_policy(bad)
    with pytest.raises(ValueError, match="reserved"):
        _ = offload.load_hosts(reserved)


def test_auto_includes_local_and_picks_least_loaded(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path))
    local = offload.local_host(tmp_path)
    probes = {
        "local": _probe(80.0, 70.0),
        "desk-a": _probe(10.0, 10.0),
        "small-ram": _probe(5.0, 5.0),
    }
    chosen = offload.select_auto(
        (local, *hosts), "build", probes, ("least_loaded", None)
    )
    assert chosen.name == "desk-a"
    assert local.cpu_cores is not None
    assert local.cpu_cores >= 1
    on_linux = Path("/proc/meminfo").is_file()  # local RAM is read from /proc/meminfo
    assert not on_linux or (local.ram_gb is not None and local.ram_gb >= 1)


def test_least_loaded_tie_uses_persisted_round_robin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    hosts = offload.load_hosts(_write_host(tmp_path))
    local = _local(tmp_path)
    probes = {
        "local": _probe(20.0, 20.0),
        "desk-a": _probe(15.0, 10.0),
        "small-ram": _probe(90.0, 90.0),
    }
    first = offload.select_auto(
        (local, *hosts), "investigate", probes, ("least_loaded", None)
    )
    second = offload.select_auto(
        (local, *hosts), "investigate", probes, ("least_loaded", None)
    )
    assert {first.name, second.name} == {"local", "desk-a"}
    cursor = tmp_path / "state" / "agent-ops" / "offload_cursor.json"
    assert cursor.is_file()
    payload = json.loads(cursor.read_text(encoding="utf-8"))
    assert payload["last"] == second.name


def test_round_robin_rotates_eligible_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    hosts = offload.load_hosts(_write_host(tmp_path))
    local = _local(tmp_path)
    probes = {
        "local": _probe(10.0, 10.0),
        "desk-a": _probe(10.0, 10.0),
        "small-ram": _probe(10.0, 10.0),
    }
    names = [
        offload.select_auto(
            (local, *hosts), "investigate", probes, ("round_robin", None)
        ).name
        for _ in range(3)
    ]
    assert names == ["desk-a", "local", "small-ram"]


def test_local_first_keeps_eligible_local_host(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path))
    local = _local(tmp_path)
    probes = {
        "local": _probe(40.0, 40.0),
        "desk-a": _probe(5.0, 5.0),
        "small-ram": _probe(5.0, 5.0),
    }
    chosen = offload.select_auto(
        (local, *hosts), "build", probes, ("local_first", None)
    )
    assert chosen.name == "local"
    probes["local"] = _probe(100.0, 40.0)
    fallback = offload.select_auto(
        (local, *hosts), "build", probes, ("local_first", None)
    )
    assert fallback.name == "desk-a"


def test_estimate_reads_repo_fingerprint_and_mode(tmp_path: Path) -> None:
    rust = tmp_path / "rust"
    rust.mkdir()
    _ = (rust / ".git").mkdir()
    _ = (rust / ".git/HEAD").write_text("ref: refs/heads/master\n")
    _ = (rust / "Cargo.toml").write_text('[package]\nname = "app"\n', encoding="utf-8")
    nested = rust / "src"
    nested.mkdir()
    heavy = offload.estimate_workload(nested, "build")
    assert heavy.workload_class == "build"
    assert heavy.needs_build is True
    assert heavy.cpu_heavy is True
    assert heavy.est_ram_gb >= 8
    light = offload.estimate_workload(rust, "investigate")
    assert light.needs_build is False
    assert light.cpu_heavy is False
    docs = tmp_path / "docs"
    docs.mkdir()
    _ = (docs / "README.md").write_text("# hi\n", encoding="utf-8")
    plain = offload.estimate_workload(docs, "build")
    assert plain.needs_build is False
    assert plain.cpu_heavy is False
    gpu = offload.estimate_workload(rust, "build", gpu=True)
    assert gpu.needs_gpu is True
    assert gpu.workload_class == "gpu"
    ci = offload.estimate_workload(rust, "investigate", "ci")
    assert ci.workload_class == "ci"
    assert ci.needs_build is True
    assert ci.cpu_heavy is True
    assert ci.est_ram_gb >= 8


def test_estimate_fingerprint_classes(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()  # An empty sandbox marker is not a repository.
    cpp = tmp_path / "cpp"
    cpp.mkdir()
    _ = (cpp / "CMakeLists.txt").write_text("project(app)\n", encoding="utf-8")
    cmake = offload.estimate_workload(cpp, "build")
    assert cmake.needs_build is True
    assert cmake.cpu_heavy is True
    assert cmake.est_ram_gb >= 8
    meson = tmp_path / "meson"
    meson.mkdir()
    _ = (meson / "meson.build").write_text("project('app')\n", encoding="utf-8")
    meson_est = offload.estimate_workload(meson, "release")
    assert meson_est.workload_class == "build"
    assert meson_est.needs_build is True
    ts = tmp_path / "ts"
    ts.mkdir()
    _ = (ts / "package.json").write_text('{"name":"app"}\n', encoding="utf-8")
    ui = offload.estimate_workload(ts, "build")
    assert ui.needs_build is True
    assert ui.est_ram_gb == 3
    assert ui.cpu_heavy is False
    _ = (ts / "package.json").write_text(
        '{"devDependencies":{"playwright":"1"}}\n', encoding="utf-8"
    )
    play = offload.estimate_workload(ts, "build")
    assert play.est_ram_gb == 4
    py = tmp_path / "py"
    py.mkdir()
    _ = (py / "pyproject.toml").write_text(
        '[project]\nname = "app"\n', encoding="utf-8"
    )
    python = offload.estimate_workload(py, "build")
    assert python.needs_build is True
    assert python.est_ram_gb == 2
    assert python.cpu_heavy is False
    fuzz = offload.estimate_workload(py, "review", "fuzz")
    assert fuzz.workload_class == "fuzz"
    assert fuzz.needs_build is True
    assert fuzz.cpu_heavy is True


def test_auto_keeps_heavy_build_off_small_ram_host(tmp_path: Path) -> None:
    rust = tmp_path / "repo"
    rust.mkdir()
    _ = (rust / "Cargo.toml").write_text('[package]\nname = "app"\n', encoding="utf-8")
    hosts = offload.load_hosts(_write_host(tmp_path))
    local = offload.local_host(rust)
    estimate = offload.estimate_workload(rust, "build")
    probes = {
        "local": _probe(90.0, 90.0),
        "desk-a": _probe(20.0, 20.0),
        "small-ram": _probe(5.0, 5.0),
    }
    chosen = offload.select_auto(
        (local, *hosts),
        estimate.workload_class,
        probes,
        ("least_loaded", estimate),
    )
    assert chosen.name == "desk-a"
    light = offload.estimate_workload(rust, "investigate")
    probes["desk-a"] = _probe(96.0, 20.0)
    probes["local"] = _probe(100.0, 90.0)
    spread = offload.select_auto(
        (local, *hosts),
        light.workload_class,
        probes,
        ("least_loaded", light),
    )
    assert spread.name == "small-ram"


def test_auto_skips_host_without_free_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rust = tmp_path / "repo"
    rust.mkdir()
    _ = (rust / "Cargo.toml").write_text('[package]\nname = "app"\n', encoding="utf-8")
    estimate = offload.estimate_workload(rust, "build")
    cramped = offload.OffloadHost(
        name="desk-b",
        ssh_host="desk-b.example",
        herdr_machine="desk-b-herdr",
        cpu_cores=16,
        ram_gb=8,
        workload_classes=("build",),
        repo_root="/srv/work/app",
    )
    roomy = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        herdr_machine="desk-a-herdr",
        cpu_cores=16,
        ram_gb=64,
        workload_classes=("build",),
        repo_root="/srv/work/app",
    )
    local = offload.local_host(rust)
    probes = {
        "local": _probe(100.0, 90.0),
        "desk-a": _probe(40.0, 40.0),
        "desk-b": _probe(5.0, 10.0),
    }
    chosen = offload.select_auto(
        (local, cramped, roomy),
        estimate.workload_class,
        probes,
        ("least_loaded", estimate),
    )
    assert chosen.name == "desk-a"


def test_dispatch_dry_run_prints_estimate_without_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = init_repo(tmp_path)
    _ = (repo / "pyproject.toml").write_text(
        '[project]\nname = "app"\n', encoding="utf-8"
    )
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    launched = {"count": 0}

    def boom(*_a: object, **_k: object) -> object:
        launched["count"] += 1
        raise AssertionError("dry-run launched a worker")

    monkeypatch.setattr(dispatch_worker, "make_runner", boom)
    monkeypatch.setattr(dispatch_worker, "start_agent_verified", boom)
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe(10.0, 10.0)
    )
    monkeypatch.setattr(offload, "probe_local", lambda: _probe(10.0, 10.0))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    argv = ["dispatch", str(repo), "Inspect logs", "--mode", "investigate"]
    assert cli.main([*argv, "--machine", "auto", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "workload_class" in out
    assert "needs_build" in out
    assert launched["count"] == 0
    assert not (tmp_path / "state" / "agent-ops" / "offload_cursor.json").exists()


def test_dispatch_records_estimate_in_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path)
    _ = (repo / "Cargo.toml").write_text('[package]\nname = "app"\n', encoding="utf-8")
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe(10.0, 10.0)
    )
    monkeypatch.setattr(offload, "probe_local", lambda: _probe(90.0, 90.0))
    _stub_workspace(monkeypatch)
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Fix docs", kind="claude", machine="auto", scope="docs-only"
    )
    result = dispatch_worker.dispatch_worker(opts, runner=_herdr(_fake_herdr([])))
    assert not result.error
    meta_path = (
        tmp_path / "state" / "agent-ops" / "dispatches" / f"{result.dispatch_id}.json"
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    estimate = meta["estimate"]
    assert estimate["workload_class"] == "build"
    assert estimate["needs_build"] is True
    assert estimate["cpu_heavy"] is True
    assert meta["machine"] == "desk-a"


def _ssh_local(repo: Path) -> object:
    def ssh(argv: Sequence[str]) -> CommandResult:
        command = argv[-1]
        done = subprocess.run(
            command,
            shell=True,
            check=False,
            capture_output=True,
            text=True,
            cwd=repo,
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    return ssh


def test_remote_workspace_syncs_dispatch_branch(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    host = offload.load_hosts(_write_host(tmp_path))[0]
    host = offload.OffloadHost(
        **{
            **host.__dict__,
            "repo_root": str(repo),
            "workspace_root": str(repo / ".worktrees"),
        }
    )
    commit = git(repo, "rev-parse", "HEAD")
    cwd = offload.prepare_workspace(host, "d-test", commit, ssh=_ssh_local(repo))
    worktree = Path(cwd)
    assert worktree.is_dir()
    assert git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == "dispatch/d-test"
    assert git(worktree, "rev-parse", "HEAD") == commit
    _ = git(worktree, "checkout", "-b", "other")
    with pytest.raises(ValueError, match="could not create workspace"):
        _ = offload.prepare_workspace(host, "d-test", commit, ssh=_ssh_local(repo))


def test_cleanup_removes_only_clean_merged_expired_workspaces(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_root=str(repo / ".worktrees"),
        workspace_retention_hours=24,
    )
    ssh = _ssh_local(repo)
    commit = git(repo, "rev-parse", "HEAD")
    expired = Path(offload.prepare_workspace(host, "d-old", commit, ssh=ssh))
    dirty = Path(offload.prepare_workspace(host, "d-dirty", commit, ssh=ssh))
    unmerged = Path(offload.prepare_workspace(host, "d-open", commit, ssh=ssh))
    _ = git(repo, "merge", "--ff-only", "dispatch/d-old")
    _ = git(repo, "merge", "--ff-only", "dispatch/d-dirty")
    _ = (dirty / "scratch.txt").write_text("dirty\n", encoding="utf-8")
    _ = (unmerged / "work.txt").write_text("open\n", encoding="utf-8")
    _ = git(unmerged, "add", "work.txt")
    _ = git(unmerged, "commit", "-m", "open work")
    old = time.time() - (25 * 3600)
    os.utime(expired, (old, old))
    os.utime(dirty, (old, old))
    os.utime(unmerged, (old, old))
    removed = offload.cleanup_workspaces(host, ssh=ssh, now=time.time())
    assert expired in removed or str(expired) in {str(path) for path in removed}
    assert not expired.exists()
    assert dirty.exists()
    assert unmerged.exists()


def test_workspace_max_gb_refuses_when_still_over_quota(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_root=str(repo / ".worktrees"),
        workspace_max_gb=0,
    )
    commit = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="workspace_max_gb"):
        _ = offload.prepare_workspace(host, "d-full", commit, ssh=_ssh_local(repo))


def test_auto_skips_host_over_gpu_cap(tmp_path: Path) -> None:
    hosts = offload.load_hosts(_write_host(tmp_path))
    local = _local(tmp_path)
    estimate = offload.WorkloadEstimate("gpu", False, True, 1, False)
    probes = {
        "local": offload.ProbeResult(True, 90.0, 50.0, 0, "", True, 10.0),
        "desk-a": offload.ProbeResult(True, 10.0, 10.0, 0, "", True, 95.0),
        "small-ram": _probe(5.0, 5.0),
    }
    hosts = tuple(
        replace(h, max_gpu_pct=80) if h.name == "desk-a" else h for h in hosts
    )
    chosen = offload.select_auto(
        (local, *hosts), "gpu", probes, ("least_loaded", estimate)
    )
    assert chosen.name == "local"


def _cleanup_reply(cmd: str, listed: str) -> CommandResult | None:
    replies = (
        ("find ", CommandResult(0, listed, "")),
        ("branch --list", CommandResult(0, "dispatch/d-old\n", "")),
        ("rev-parse --abbrev-ref HEAD", CommandResult(0, "dispatch/d-old\n", "")),
        ("python3 -c", CommandResult(1, "", "")),
    )
    for needle, result in replies:
        if needle in cmd:
            return result
    if "rev-parse --verify" in cmd:
        return CommandResult(0 if " main" in cmd else 1, "abc\n", "")
    if "test -d" in cmd:
        return CommandResult(0 if listed else 1, "", "")
    return None


def _cleanup_fail(
    kind: str, err: str, code: int = 255, listed: str = ""
) -> Callable[[Sequence[str]], CommandResult]:
    def ssh(argv: Sequence[str]) -> CommandResult:
        cmd = argv[-1]
        if kind in cmd:
            return CommandResult(code, "", err)
        found = _cleanup_reply(cmd, listed)
        return found if found is not None else CommandResult(0, "", "")

    return ssh


def test_cleanup_fails_when_workspace_list_fails(tmp_path: Path) -> None:
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(tmp_path),
        workspace_root=str(tmp_path / "ws"),
    )
    listed = f"{tmp_path / 'ws' / 'dispatch-d-old'}\n"
    cases = (
        ("find failed", _cleanup_fail("find ", "find failed", 1)),
        ("ssh failed", _cleanup_fail("test -d", "ssh failed")),
        ("merge-base ssh failed", _cleanup_fail("merge-base", "merge-base ssh failed")),
        (
            "merge-base ssh failed",
            _cleanup_fail("merge-base", "merge-base ssh failed", listed=listed),
        ),
        (
            "rev-parse ssh failed",
            _cleanup_fail("rev-parse --verify", "rev-parse ssh failed"),
        ),
    )
    for match, ssh in cases:
        with pytest.raises(ValueError, match=match):
            _ = offload.cleanup_workspaces(host, ssh=ssh, now=10**12)


def test_failed_auto_summary_does_not_claim_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path)
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    down = offload.ProbeResult(False, 0, 0, 0, "down")
    monkeypatch.setattr(offload, "probe_host", lambda host, _ssh=None: down)
    monkeypatch.setattr(offload, "probe_local", lambda: _probe(100.0, 99.0, 9))
    opts = dispatch_worker.DispatchOptions(
        str(repo), "Inspect logs", "investigate", "claude", machine="auto", dry_run=True
    )
    result = dispatch_worker.dispatch_worker(opts)
    assert result.error
    assert "machine=local" not in result.policy_note
    assert "machine=none" in result.policy_note


def test_interactive_auto_stays_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path)
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(offload, "probe_host", lambda host, _ssh=None: _probe(5.0, 5.0))
    monkeypatch.setattr(offload, "probe_local", lambda: _probe(40.0, 40.0))
    opts = dispatch_worker.DispatchOptions(
        str(repo),
        "Inspect logs",
        "investigate",
        "claude",
        interactive=True,
        machine="auto",
    )
    result = dispatch_worker.dispatch_worker(opts, runner=_herdr(_fake_herdr([])))
    assert not result.error
    meta_path = (
        tmp_path / "state" / "agent-ops" / "dispatches" / f"{result.dispatch_id}.json"
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["machine"] == "local"


def test_dry_run_refuses_interactive_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path)
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe(10.0, 10.0)
    )
    opts = dispatch_worker.DispatchOptions(
        str(repo),
        "Inspect logs",
        "investigate",
        "claude",
        interactive=True,
        machine="desk-a",
        dry_run=True,
    )
    result = dispatch_worker.dispatch_worker(opts)
    assert result.error
    assert "interactive" in result.error


def test_cleanup_keeps_busy_or_switched_workspaces(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_root=str(repo / ".worktrees"),
        workspace_retention_hours=24,
    )
    ssh = _ssh_local(repo)
    commit = git(repo, "rev-parse", "HEAD")
    busy = Path(offload.prepare_workspace(host, "d-busy", commit, ssh=ssh))
    switched = Path(offload.prepare_workspace(host, "d-switch", commit, ssh=ssh))
    _ = git(repo, "merge", "--ff-only", "dispatch/d-busy")
    _ = git(repo, "merge", "--ff-only", "dispatch/d-switch")
    _ = git(switched, "checkout", "--detach")
    old = time.time() - (25 * 3600)
    os.utime(busy, (old, old))
    os.utime(switched, (old, old))
    holder = subprocess.Popen(["sleep", "30"], cwd=busy)
    try:
        removed = offload.cleanup_workspaces(host, ssh=ssh, now=time.time())
    finally:
        holder.kill()
        _ = holder.wait()
    kept = {str(path) for path in removed}
    assert str(busy) not in kept
    assert busy.exists()
    assert str(switched) not in kept
    assert switched.exists()


def test_cleanup_deletes_merged_branch_when_head_diverged(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_root=str(repo / ".worktrees"),
        workspace_retention_hours=24,
    )
    ssh = _ssh_local(repo)
    commit = git(repo, "rev-parse", "HEAD")
    expired = Path(offload.prepare_workspace(host, "d-old", commit, ssh=ssh))
    _ = (expired / "done.txt").write_text("done\n", encoding="utf-8")
    _ = git(expired, "add", "done.txt")
    _ = git(expired, "commit", "-m", "done")
    _ = git(repo, "merge", "--ff-only", "dispatch/d-old")
    _ = git(repo, "checkout", "-b", "side", commit)
    old = time.time() - (25 * 3600)
    os.utime(expired, (old, old))
    removed = offload.cleanup_workspaces(host, ssh=ssh, now=time.time())
    assert str(expired) in {str(path) for path in removed}
    assert not expired.exists()


def _branch_delete_reply(cmd: str, path: Path) -> CommandResult:
    stdout = f"{path}\n" if "find " in cmd else ""
    if "stat -c %Y" in cmd:
        stdout = "1\n"
    if "rev-parse --verify" in cmd:
        stdout = "abc\n"
        if " main" not in cmd and not cmd.endswith(" main"):
            return CommandResult(1, stdout, "")
    if "rev-parse --abbrev-ref HEAD" in cmd:
        stdout = "dispatch/d-old\n"
    if "python3 -c" in cmd:
        return CommandResult(1, "", "")
    return CommandResult(0, stdout, "")


def _branch_delete_ssh(path: Path) -> Callable[[Sequence[str]], CommandResult]:
    def ssh(argv: Sequence[str]) -> CommandResult:
        cmd = argv[-1]
        if "worktree remove" in cmd:
            return CommandResult(1, "", "branch delete failed")
        return _branch_delete_reply(cmd, path)

    return ssh


def test_cleanup_fails_when_branch_delete_fails(tmp_path: Path) -> None:
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(tmp_path),
        workspace_root=str(tmp_path / "ws"),
    )
    path = tmp_path / "ws" / "dispatch-d-old"
    path.mkdir(parents=True)
    with pytest.raises(ValueError, match="branch delete failed"):
        _ = offload.cleanup_workspaces(host, ssh=_branch_delete_ssh(path), now=10**12)


def test_cleanup_uses_default_worktrees_when_workspace_root_empty(
    tmp_path: Path,
) -> None:
    repo = init_repo(tmp_path)
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_retention_hours=24,
    )
    ssh = _ssh_local(repo)
    commit = git(repo, "rev-parse", "HEAD")
    placed = offload.OffloadHost(
        **{**host.__dict__, "workspace_root": str(repo / ".worktrees")}
    )
    expired = Path(offload.prepare_workspace(placed, "d-old", commit, ssh=ssh))
    _ = git(repo, "merge", "--ff-only", "dispatch/d-old")
    old = time.time() - (25 * 3600)
    os.utime(expired, (old, old))
    removed = offload.cleanup_workspaces(host, ssh=ssh, now=time.time())
    assert str(expired) in {str(path) for path in removed}
    assert not expired.exists()


def test_cleanup_removes_leftover_merged_dispatch_branch(tmp_path: Path) -> None:
    repo = init_repo(tmp_path)
    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        repo_root=str(repo),
        workspace_root=str(repo / ".worktrees"),
    )
    ssh = _ssh_local(repo)
    commit = git(repo, "rev-parse", "HEAD")
    expired = Path(offload.prepare_workspace(host, "d-old", commit, ssh=ssh))
    _ = git(repo, "merge", "--ff-only", "dispatch/d-old")
    _ = git(repo, "worktree", "remove", str(expired))
    removed = offload.cleanup_workspaces(host, ssh=ssh, now=time.time())
    assert "dispatch/d-old" in removed
    branches = git(repo, "branch", "--list", "dispatch/d-old")
    assert branches == ""


def test_cleanup_dry_run_lists_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload,
        "cleanup_workspaces",
        lambda host, dry_run=False: (
            ("/srv/work/app/.worktrees/dispatch-d-old",)
            if host.name == "desk-a"
            else ()
        ),
    )
    assert cli.main(["offload", "cleanup", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "/srv/work/app/.worktrees/dispatch-d-old" in out


def test_placed_cwd_refuses_unreadable_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import dispatch_offload

    host = offload.OffloadHost(
        name="desk-a",
        ssh_host="desk-a.example",
        herdr_machine="desk-a-herdr",
        repo_root="/srv/work/app",
        workspace_root="/srv/work/app/.worktrees",
    )
    place = offload.Placement(host, host.repo_root, "", True)
    monkeypatch.setattr(
        dispatch_offload,
        "make_runner",
        lambda _name: lambda _args: CommandResult(1, "", "rev-parse failed"),
    )
    with pytest.raises(ValueError, match="HEAD"):
        _ = dispatch_offload.placed_cwd(place, None, tmp_path, ("d-test", "build"))


def test_remote_waiting_prompt_does_not_send_brief(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = init_repo(tmp_path)
    _ = _write_host(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        offload, "probe_host", lambda host, _ssh=None: _probe(10.0, 10.0)
    )
    _stub_workspace(monkeypatch)
    waiting = dispatch_worker.start_agent_verified

    def start(*args: object, **kwargs: object) -> object:
        launched = waiting(*args, **kwargs)
        return launched.__class__(**{**launched.__dict__, "waiting_on_prompt": True})

    monkeypatch.setattr(dispatch_worker, "start_agent_verified", start)

    def boom(*_a: object, **_k: object) -> object:
        raise AssertionError("remote brief sent while waiting on a startup prompt")

    monkeypatch.setattr(dispatch_worker, "prompt_dispatch", boom)
    monkeypatch.setattr(
        dispatch_worker, "make_runner", lambda _name: _herdr(_fake_herdr([]))
    )
    argv = ["dispatch", str(repo), "Read logs", "--mode", "investigate"]
    assert cli.main([*argv, "--machine", "desk-a", "--kind", "claude"]) == 1
    assert "brief not delivered" in capsys.readouterr().err
    assert cli.main([*argv, "--kind", "claude"]) == 0
    assert "dispatch inbox" in capsys.readouterr().out
