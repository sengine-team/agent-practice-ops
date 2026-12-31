"""Use the service wire format and account for incomplete ticks."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from agent_ops import telemetry_store
from agent_ops.tick_cost import tick_cost
from agent_ops.tick_runner import Result, _line

if TYPE_CHECKING:
    from pathlib import Path


def test_tick_cost(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = _line(Result("clean", "exit", 0, 100, 30, 100))
    second = _line(Result("clean", "signal", 143, 200, 40, 85))
    third = _line(Result("layout", "exit", 0, 100, 60, 200))
    path = tmp_path / "journal"
    _ = path.write_text(f"worker\n{third}\n{first}\n{second}\nagent_ops_tick bad\n")
    assert telemetry_store.command("ticks", path) == 0
    output = capsys.readouterr().out
    assert output.index('"clean"') < output.index('"layout"')
    assert '"rejected": 1' in output
    assert '"cpu_ms": 130' in output
    assert tick_cost([first.encode(), second.encode()])["steps"] == [
        {
            "step": "clean",
            "count": 2,
            "failures": 1,
            "cpu_ms": 70,
            "elapsed_ms": 300,
            "max_rss_kib": 100,
        }
    ]
    with pytest.raises(ValueError, match="No tick samples"):
        _ = tick_cost([b"no metrics"])


def test_new_service_peak_is_not_counted_again(tmp_path: Path) -> None:
    from agent_ops.tick_memory import Memory

    service = tmp_path / "user.slice/agent-ops-tick.service"
    service.mkdir(parents=True)
    membership = tmp_path / "cgroup"
    _ = membership.write_text("0::/user.slice/other.scope\n")
    assert Memory.start(membership, tmp_path) is None
    _ = membership.write_text("0::/user.slice/agent-ops-tick.service\n")
    peak = service / "memory.peak"
    _ = peak.write_text("100")
    watch = Memory.start(membership, tmp_path)
    assert watch
    _ = (service / "memory.current").write_text("400")
    _ = (service / "memory.stat").write_text("anon 240\nfile 150\n")
    watch.sample()
    _ = peak.write_text("500")
    clean = _line(Result("clean", "exit", 0, 1, 1, 1, watch.fields()))
    later = Memory.start(membership, tmp_path)
    assert later
    layout = _line(Result("layout", "exit", 0, 1, 1, 1, later.fields()))
    report = tick_cost([clean.encode(), layout.encode()])
    assert report["new_service_high_bytes"] == {"clean": 500}
    assert report["largest_sample_bytes"] == {
        "clean": {"current": 400, "anon": 240, "file": 150}
    }
    peak.unlink()
    assert later.fields() == ""


def test_sampling_does_not_reap_the_child(tmp_path: Path) -> None:
    import subprocess
    import sys

    from agent_ops.tick_memory import Memory

    _ = (tmp_path / "memory.current").write_text("900")
    _ = (tmp_path / "memory.stat").write_text("anon 450\nfile 400\n")
    watch = Memory(tmp_path, 0)
    with subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read(); raise SystemExit(4)"],
        stdin=subprocess.PIPE,
    ) as proc:
        real_sample = watch.sample

        def sample_and_release() -> None:
            real_sample()
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()

        watch.sample = sample_and_release
        watch.observe(proc.pid)
        assert proc.wait() == 4
    assert watch.sampled == 900
