"""Isolated dispatch watches and bounded raw registry checks."""

from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING

import pytest
from agent_ops import (
    build_monitor,
    build_probes,
    build_watches,
    cli,
    dispatch_worktree_store,
)
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


def test_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    path = tmp_path / "dispatch-worktrees.json"
    row = {"dispatch_id": "d", "worktree": "p", "status": "active"}
    deadline = time.monotonic() + 3
    lookup = dispatch_worktree_store.build_lifecycle
    _ = path.write_text(json.dumps([row]).ljust(4194304))
    assert lookup("d", "p", deadline) == "active"
    with path.open("a") as handle:
        _ = handle.write(" ")
    assert lookup("d", "p", deadline) == "unknown"
    for rows in ([row, row], [{"dispatch_id": "d", "worktree": "p"}]):
        _ = path.write_text(json.dumps(rows))
        assert lookup("d", "p", deadline) == "unknown"


@pytest.mark.parametrize("provision", [True, False])
def test_dispatch_watch(
    provision: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    for key in (
        "AGENT_OPS_DISPATCH_ID",
        "AGENT_OPS_MODE",
        "AGENT_RUNS_UNIT",
        "AGENT_RUNS_MODE",
    ):
        monkeypatch.delenv(key, raising=False)
    row = {"dispatch_id": "d", "worktree": str(tmp_path), "status": "active"}
    registry = tmp_path / "dispatch-worktrees.json"
    _ = registry.write_text(json.dumps([row]))
    proc = tmp_path / "proc"
    monkeypatch.setattr(build_probes, "PROC", proc)
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    _ = boot.write_text("boot")
    pid = proc / str(os.getpid())
    task = pid / "task/1"
    task.mkdir(parents=True)
    _ = (task / "children").write_text("")
    _ = (pid / "stat").write_text("1 (example) S " + "0 " * 19)
    called: list[str] = []

    def execute(_cmd: str, argv: list[str]) -> None:
        called.extend(argv)

    monkeypatch.setattr(os, "execvp", execute)

    def run(*argv: str) -> int:
        return cli.main(["build-progress", *argv])

    if provision:
        assert run("provision", "d", str(tmp_path)) == 0
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "d")
    assert run("run", "--probe", "log", "--", "make") == 0
    path = build_watches.keyed(tmp_path / "agent-ops", "d")
    if provision:
        legacy = path.with_name("build-heartbeat.json")
        _ = path.rename(legacy)
        _ = path.with_suffix(".lock").rename(legacy.with_suffix(".lock"))
        path = legacy
    saved = path.read_bytes()
    assert run("run", "--probe", "log", "--", "other") == 1
    assert called == ["make"]
    assert saved == path.read_bytes()
    assert run("sample") == 0
    slot = JsonObject(json.loads(path.read_text()))
    assert slot["status"] == "quiet"
    sample = slot["sample"]
    assert isinstance(sample, dict)
    slot["attempt"] = sample["mono"] = time.monotonic_ns() - 61_000_000_000
    sample["uptime"] = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - 61_000_000_000
    sample["wall"] = time.time_ns() - 61_000_000_000
    sample["since"] = time.monotonic_ns() - 1_801_000_000_000
    _ = path.write_text(json.dumps(slot))
    assert run("sample") == 0
    assert '"state":"pending"' in path.read_text()
    (alert,) = build_monitor.stalls(
        path.parent, dispatch_worktree_store.build_lifecycle
    )
    assert alert is not None
    assert alert[0] == tmp_path
    assert "stall:d" in alert[1]
    row["status"] = "merged"
    _ = registry.write_text(json.dumps([row]))
    assert run("sample") == 0
    assert (
        build_monitor.stalls(path.parent, dispatch_worktree_store.build_lifecycle) == []
    )
    saved = path.read_bytes()
    assert run("show", "d") == 0
    out = capsys.readouterr().out
    assert '"state": "recorded"' in out
    assert '"status": "unknown"' in out
    assert saved == path.read_bytes()


def test_automatic_verify_observer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from agent_ops import verification_cli

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "worker")
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-b", "master"],
        ["commit", "--allow-empty", "-m", "base"],
        ["commit", "--allow-empty", "-m", "candidate"],
    ):
        _ = subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=repo,
            check=True,
            capture_output=True,
        )
    row = {"dispatch_id": "worker", "worktree": str(repo), "status": "active"}
    _ = (tmp_path / "dispatch-worktrees.json").write_text(json.dumps([row]))
    path = build_watches.keyed(tmp_path / "agent-ops", "worker")
    calls: list[bool] = []

    def verify(root: Path, _decision: object) -> int:
        before = path.read_bytes() if path.exists() else None
        with build_monitor.observe_verification(
            root, path.parent, dispatch_worktree_store.build_lifecycle
        ):
            assert (path.read_bytes() if path.exists() else None) == before
        calls.append(before is not None and b"auto_verify" in before)
        return 7

    monkeypatch.setattr(verification_cli, "run_tier", verify)
    cmd = ["verify", "--repo", str(repo), "--run"]
    assert cli.main(cmd) == 7
    assert not path.exists()
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "wrong")
    assert cli.main(cmd) == 7
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "worker")
    _ = path.write_bytes(b'{"status":"unregistered"}')
    assert cli.main(cmd) == 7
    assert path.read_bytes() == b'{"status":"unregistered"}'
    assert calls == [True, False, False]


def test_independent_watches_and_bad_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    legacy = state / "build-heartbeat.json"
    _ = legacy.write_bytes(b"{broken")
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    first = build_watches.keyed(state, "a")
    second = build_watches.keyed(state, "b")

    def active(dispatch: str, repo: str, _deadline: float) -> str:
        return "active" if str(tmp_path / dispatch) == repo else "unknown"

    args = build_monitor.Arguments(build_action="sample")
    monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "a")
    with build_monitor.observe_verification(a, state, active):
        monkeypatch.setenv("AGENT_OPS_DISPATCH_ID", "b")
        with build_monitor.observe_verification(b, state, active):
            with build_monitor._observer_lock(first):
                assert build_monitor.command(args, state, active) == 1
            assert "sample" not in build_monitor._read(first)
            assert "sample" in build_monitor._read(second)
            assert legacy.read_bytes() == b"{broken"
            legacy.unlink()
            assert build_monitor.command(args, state, active) == 0
            for path in (first, second):
                slot = build_monitor._read(path)
                sample = slot["sample"]
                assert isinstance(sample, JsonObject)
                sample.update(
                    cpu_covered=True,
                    files_covered=True,
                    since=int(str(sample["mono"])) - 1801_000_000_000,
                )
                slot["status"] = "stalled"
                _ = path.write_text(json.dumps(slot))
            assert {w for w, _ in build_monitor.stalls(state, active)} == {a, b}
        assert not second.exists()
        assert [w for w, _ in build_monitor.stalls(state, active)] == [a]
    assert not first.exists()


def test_lifecycle_refreshes_on_registry_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_OPS_STATE_DIR", str(tmp_path))
    path = tmp_path / "dispatch-worktrees.json"
    row = {"dispatch_id": "a", "worktree": "wt", "status": "active"}
    _ = path.write_text(json.dumps([row]))
    lookup = dispatch_worktree_store.build_lifecycles()
    deadline = time.monotonic() + 3
    assert lookup("a", "wt", deadline) == "active"
    assert lookup("a", "unrelated", deadline) == "unknown"
    _ = path.write_text(json.dumps([row, row]))
    assert lookup("a", "wt", deadline) == "unknown"
