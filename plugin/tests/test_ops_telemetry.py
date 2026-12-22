"""Isolated storage with the volume check replaced only in scratch."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import ops_telemetry, telemetry_store
from agent_ops.telemetry_report import report

if TYPE_CHECKING:
    from pathlib import Path


def test_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    root = tmp_path / "agent-ops" / "telemetry"
    root.mkdir(mode=0o700, parents=True)
    assert telemetry_store.command("provision") == 1
    monkeypatch.setattr(telemetry_store, "_volume", lambda _path, _fd: None)
    assert telemetry_store.command("provision") == 0
    path = root / "ops.jsonl"
    monkeypatch.delenv("AGENT_OPS_TELEMETRY", raising=False)
    with ops_telemetry.measure("cli", "tick"):
        pass
    assert path.stat().st_size == 0
    monkeypatch.setenv("AGENT_OPS_TELEMETRY", "1")
    _ = path.write_bytes(b"partial")
    with (
        ops_telemetry.measure("cli", "tick"),
        ops_telemetry.measure("tick-step", "integrate", "private-text"),
    ):
        pass
    data = path.read_bytes()
    assert b"private-text" not in data
    result = report(data.splitlines(keepends=True))
    assert result["rejected"] == 1
    assert result["peak_overlap"] == {"cli": 1, "job": 0, "hook": 0, "tick-step": 1}
    assert telemetry_store.command("rotate") == 0
    assert (root / "ops.0.jsonl").read_bytes() == data
    path.unlink()
    path.symlink_to(root / "ops.0.jsonl")
    with pytest.raises(RuntimeError), ops_telemetry.measure("hook", "Stop"):
        raise RuntimeError
    assert path.read_bytes() == data


def test_services(tmp_path: Path) -> None:
    from agent_ops.telemetry_service import services

    path = tmp_path / "service.jsonl"
    row = '{"InvocationID":"0123456789abcdef0123456789abcdef","Result":"oom-kill","MemoryPeak":42,"before":{"boot_id":"a","host_cpu_some_us":4,"cgroup_cpu_some_us":2},"after":{"boot_id":"a","host_cpu_some_us":6,"cgroup_cpu_some_us":3}}\n'
    _ = path.write_text(row * 2)
    items = services(path)
    assert len(items) == 1
    assert items[0]["cgroup_peak_bytes"] == 42
    pressure = items[0]["pressure"]
    assert isinstance(pressure, dict)
    assert pressure["host_cpu_some_us"] == 2
    assert pressure["cgroup_cpu_some_us"] is None


def test_every_tick_step_has_a_fixed_job_name() -> None:
    from agent_ops import tick_runner

    labels = {
        ops_telemetry.TICK_COMMANDS.get(step.argv, step.argv[0])
        for step in tick_runner.STEPS
    }
    assert len(labels) == len(tick_runner.STEPS)
    assert labels <= ops_telemetry.OPERATIONS["job"]
    assert ("handoff", "add", "private") not in ops_telemetry.TICK_COMMANDS
