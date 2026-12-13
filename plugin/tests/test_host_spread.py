"""Worker admission numbers, spreading auto dispatch over hosts, and the GPU rule."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
from agent_ops import (
    dispatch_offload,
    dispatch_worker,
    herdr_launch,
    host_spread,
    offload,
)

_LEGION_TOML = """\
[[offload]]
name = "legion"
ssh_host = "legion.example"
herdr_machine = "l-legion"
ram_gb = 62
has_gpu = true
gpu_vram_gb = 8
max_cpu_pct = 95
max_ram_pct = 90
workload_classes = ["build", "gpu"]
repo_root = "/home/ntw/Work"
"""


def _main() -> offload.OffloadHost:
    return offload.OffloadHost(
        "local",
        "",
        ram_gb=64,
        has_gpu=True,
        workload_classes=("build", "gpu"),
        repo_root="/repo",
        local=True,
    )


def _legion(**changes: object) -> offload.OffloadHost:
    (host,) = offload.load_hosts(_config(Path(str(changes.pop("tmp")))))
    return offload.OffloadHost(**{**host.__dict__, **changes})


def _config(tmp_path: Path, body: str = _LEGION_TOML) -> Path:
    path = tmp_path / "config" / "agent-practice" / "host.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _own_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _probes(
    local_ram: float = 30.0, legion_ram: float = 10.0
) -> dict[str, offload.ProbeResult]:
    return {
        "local": offload.ProbeResult(True, 10.0, local_ram, 0, ""),
        "legion": offload.ProbeResult(True, 10.0, legion_ram, 0, ""),
    }


def test_default_reserve_is_one_heavy_ci_run_plus_margin(tmp_path: Path) -> None:
    limits = offload.AdmissionLimits()
    assert (limits.reserve_gib, limits.worker_ram_gib) == (16.0, 0.5)
    assert (limits.pending_window_s, limits.ramp_launches) == (180.0, 2)
    path = _config(tmp_path, "[build_queue]\nslots = 3\ndefault_peak_gib = 11\n")
    assert offload.load_limits(path).reserve_gib == 16.0
    _ = path.write_text(
        "[worker_admission]\nreserve_ci_runs = 2\nramp_launches = 1\n"
        "[build_queue]\nreserve_peak_gib = 4\n",
        encoding="utf-8",
    )
    loaded = offload.load_limits(path)
    assert (loaded.reserve_gib, loaded.ramp_launches) == (2 * 4 + 5, 1)


def test_local_ram_cap_leaves_the_reserve_free() -> None:
    spread = host_spread.Spread()
    assert spread.local_ram_cap(64) == 75
    assert spread.local_ram_cap(None) == 100
    assert spread.local_ram_cap(10) == 0


def test_gpu_need_defaults_under_eight_gib() -> None:
    assert host_spread.gpu_need(False) == 0.0
    assert host_spread.gpu_need(True) == host_spread.DEFAULT_GPU_GIB == 6.0
    assert host_spread.gpu_need(True, 12.0) == 12.0
    assert host_spread.gpu_need(False, 4) == 4.0
    assert host_spread.gpu_need(3.5) == 3.5


def test_only_gpu_work_over_offload_vram_is_main_only(tmp_path: Path) -> None:
    legion = _legion(tmp=tmp_path)
    assert not host_spread.gpu_short(_main(), 12.0)
    assert not host_spread.gpu_short(legion, 8.0)
    assert host_spread.gpu_short(legion, 8.5)
    assert host_spread.gpu_short(_legion(tmp=tmp_path, gpu_vram_gb=None), 2.0)
    assert host_spread.gpu_short(_legion(tmp=tmp_path, has_gpu=False), 2.0)
    assert not host_spread.gpu_short(_legion(tmp=tmp_path, has_gpu=False), 0.0)


def test_auto_places_gpu_by_memory(tmp_path: Path) -> None:
    hosts = (_main(), _legion(tmp=tmp_path))
    big = offload.estimate_workload(tmp_path, "build", gpu=12.0)
    small = offload.estimate_workload(tmp_path, "build", gpu=8.0)
    assert (big.workload_class, big.gpu_gib, small.gpu_gib) == ("gpu", 12.0, 8.0)
    choice = ("least_loaded", big)
    assert offload.select_auto(hosts, "gpu", _probes(), choice, False).name == "local"
    choice = ("least_loaded", small)
    assert offload.select_auto(hosts, "gpu", _probes(), choice, False).name == "legion"


def test_named_legion_refuses_gpu_over_its_vram(tmp_path: Path) -> None:
    _ = _config(tmp_path)
    big = offload.placement("legion", "gpu", "build", (tmp_path, False, 12.0), False)
    assert "cannot take this workload" in big.error
    fits = offload.placement("legion", "gpu", "build", (tmp_path, False, 6.0), False)
    assert (fits.error, fits.remote) == ("", True)


def test_burst_spreads_across_hosts_then_waits_for_the_ramp(tmp_path: Path) -> None:
    hosts = (_main(), _legion(tmp=tmp_path))
    picks = [offload.select_auto(hosts, "build", _probes()).name for _ in range(4)]
    assert picks == ["legion", "local", "legion", "local"]
    with pytest.raises(ValueError, match="no eligible offload host"):
        _ = offload.select_auto(hosts, "build", _probes())


def test_quiet_hosts_rank_by_headroom_under_their_own_caps(tmp_path: Path) -> None:
    hosts = (_main(), _legion(tmp=tmp_path))
    quiet = offload.select_auto(hosts, "build", _probes(30.0, 60.0), persist=False)
    assert quiet.name == "local"
    assert (
        offload.select_auto(hosts, "build", _probes(80.0, 60.0), persist=False).name
        == "legion"
    )


def test_ramp_window_expires(tmp_path: Path) -> None:
    cursor = tmp_path / "state" / "offload_cursor.json"
    spread = host_spread.load_spread(cursor, now=100.0)
    spread.record("legion", 100.0)
    spread.record("legion", 200.0)
    assert host_spread.load_spread(cursor, now=250.0).recent == {"legion": 2}
    assert host_spread.load_spread(cursor, now=290.0).recent == {"legion": 1}
    spread.record("local", 500.0)
    assert host_spread.load_spread(cursor, now=500.0).recent == {"local": 1}
    assert (cursor.parent / host_spread.LAUNCHES_NAME).is_file()
    host_spread.Spread().record("local")


def test_remote_admission_is_by_ram_with_count_only_as_ceiling(tmp_path: Path) -> None:
    legion = _legion(tmp=tmp_path)
    busy = offload.ProbeResult(True, 10.0, 10.0, 9, "")
    assert offload.over_cap(legion, busy) == ""
    capped = _legion(tmp=tmp_path, max_concurrent_workers=2)
    assert "max_concurrent_workers" in offload.over_cap(capped, busy)
    spread = host_spread.Spread()
    assert spread.blocked(legion, 88.0, 2)
    assert not spread.blocked(legion, 50.0, 2)
    assert not spread.blocked(_main(), 88.0, 2)


def test_dispatch_flags_carry_gpu_gib() -> None:
    parser = argparse.ArgumentParser()
    _ = parser.add_argument("repo")
    _ = parser.add_argument("task")
    dispatch_offload.add_offload_flags(parser)

    def gpu(*flags: str) -> float:
        args = parser.parse_args(["repo", "task", *flags])
        opts = dispatch_worker.options_from_args(
            args, lambda *_a: herdr_launch.DEFAULT_PERMISSIONS
        )
        return opts.gpu

    assert (gpu(), gpu("--gpu"), gpu("--gpu-gib", "12")) == (0.0, 6.0, 12.0)
    summary = offload.estimate_workload(Path(), "build", gpu=12.0).summary("local")
    assert "needs_gpu=true gpu_gib=12" in summary
