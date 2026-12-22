"""Shared temporary host configuration and queue fixtures."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    dispatch_gate_checks,
    dispatch_worker,
    herdr_launch,
)
from agent_ops import dispatch_queue_store as store

if TYPE_CHECKING:
    import pytest
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult

HOST = """\
[worker_admission]
worker_ram_gib = 2
floor_gib = 13
"""

REMOTE = """\
[offload_policy]
strategy = "local_first"

[[offload]]
name = "desk-a"
ssh_host = "desk-a.example"
herdr_machine = "desk-a-herdr"
ram_gb = 64
workload_classes = ["build", "investigate"]
repo_root = "/srv/work/app"
"""


def meminfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gib: float) -> None:
    path = tmp_path / "short-meminfo"
    _ = path.write_text(f"MemAvailable: {int(gib * 1024 * 1024)} kB\n")
    monkeypatch.setattr(dispatch_gate_checks, "MEMINFO", path)


def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str = HOST) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "host.toml"
    _ = path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return path


def perm(role: str, _rev: int, override: str | None) -> herdr_launch.PermSpec:
    return herdr_launch.PermSpec(override or "default", role)


def logs(tmp_path: Path, machine: str) -> DispatchOptions:
    return dispatch_worker.DispatchOptions(
        str(tmp_path), "Read logs", "investigate", "claude", machine=machine
    )


def fix(repo: Path, machine: str, task: str = "Fix it") -> DispatchOptions:
    return dispatch_worker.DispatchOptions(
        str(repo), task, "build", "claude", machine=machine, scope="existing-module-fix"
    )


def entry(entry_id: str, queued_at: float, **extra: str) -> store.QueuedDispatch:
    return replace(
        store.QueuedDispatch(entry_id, queued_at, "/srv/repo", "Fix it", "build", "ap"),
        **extra,
    )


def result(opts: DispatchOptions, **extra: str) -> DispatchResult:
    base = dispatch_worker.DispatchResult(
        "ao-x", Path(opts.repo), opts.division, "w1", "w1:p1", opts.mode, opts.kind
    )
    return replace(base, **extra)
