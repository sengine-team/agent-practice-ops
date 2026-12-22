from __future__ import annotations

from dataclasses import replace

import pytest
from agent_ops import build_progress as bp
from agent_ops.build_progress import ProcessIdentity, evaluate

SECOND = 1_000_000_000
ROOT = ProcessIdentity(100, 20)
CHILD = ProcessIdentity(101, 21)
REUSED = ProcessIdentity(100, 30)
CPU = {ProcessIdentity(pid, pid - 80): bp.CpuTicks(100, 90) for pid in range(100, 105)}
LOG = bp.FileMetadata(9, 30, 200)
FILES = {"output": None, "log": LOG}


def snapshot(seconds: int) -> bp.Observation:
    return bp.Observation(
        worktree="/selected",
        boot_id="boot",
        root=ROOT,
        tree="live",
        monotonic_ns=seconds * SECOND,
        boottime_ns=(seconds + 500) * SECOND,
        wall_ns=(seconds + 10_000) * SECOND,
        cpu=CPU,
        files=FILES,
        cpu_complete=True,
        files_complete=True,
    )


DUE = snapshot(1800)
QUIET = evaluate(None, snapshot(0))
for elapsed in range(60, 1800, 60):
    QUIET = evaluate(QUIET, snapshot(elapsed))


@pytest.mark.parametrize("threshold", [1800, 1860])
def test_idle_root_and_four_children_cross_once(threshold: int) -> None:
    before = QUIET
    if threshold == 1860:
        before = evaluate(QUIET, DUE, quiet_seconds=threshold)
    almost = evaluate(before, snapshot(threshold - 1), quiet_seconds=threshold)
    crossing = evaluate(almost, snapshot(threshold), quiet_seconds=threshold)
    resumed = evaluate(replace(crossing), snapshot(threshold + 60))
    assert almost.status == "quiet"
    assert (crossing.status, crossing.crossed_threshold) == ("stalled", True)
    assert crossing.quiet_since_ns == 0
    assert (crossing.cpu_covered, crossing.files_covered) == (True, True)
    assert (resumed.status, resumed.crossed_threshold) == ("stalled", False)


def test_reused_mappings_preserve_cpu_and_file_progress() -> None:
    cpu, files = dict(CPU), dict(FILES)
    previous = replace(QUIET, observation=replace(snapshot(1740), cpu=cpu, files=files))
    cpu[CHILD] = bp.CpuTicks(101, 90)
    files["log"] = LOG._replace(size=31)
    result = evaluate(previous, replace(DUE, cpu=cpu, files=files))
    assert result.status == "active"
    assert (result.cpu_advance, result.files_changed) == ((CHILD,), ("log",))


@pytest.mark.parametrize(
    ("path", "metadata"),
    [
        ("log", LOG._replace(mtime_ns=-1)),
        ("log", LOG._replace(inode=10)),
        ("output", LOG),
    ],
)
def test_file_progress(path: str, metadata: bp.FileMetadata) -> None:
    now = replace(DUE, files={**FILES, path: metadata}, cpu_complete=False)
    result = evaluate(QUIET, now)
    assert (result.status, result.files_changed) == ("active", (path,))
    assert (result.cpu_covered, result.files_covered) == (False, True)


@pytest.mark.parametrize(
    "now",
    [
        replace(DUE, files={"output": None}, files_complete=False),
        replace(DUE, cpu_complete=False),
        replace(DUE, cpu={ROOT: CPU[ROOT]}),
        replace(DUE, cpu={**CPU, CHILD: bp.CpuTicks(99, 92)}),
        replace(DUE, tree="uncertain"),
        replace(DUE, tree="exited"),
        replace(DUE, cpu={}),
    ],
)
def test_inconclusive_evidence_breaks_quiet(now: bp.Observation) -> None:
    result = evaluate(QUIET, now)
    assert (result.status, result.crossed_threshold) == ("unknown", False)


@pytest.mark.parametrize(
    "now",
    [
        replace(DUE, boot_id="reboot"),
        replace(DUE, boottime_ns=2_400 * SECOND),
        replace(DUE, wall_ns=11_600 * SECOND),
        replace(DUE, monotonic_ns=1_740 * SECOND),
        replace(DUE, root=REUSED, cpu={REUSED: bp.CpuTicks(3, 4)}),
        replace(DUE, worktree="/unrelated", files={**FILES, "output": LOG}),
        snapshot(1831),
    ],
)
def test_discontinuity_starts_new_baseline(now: bp.Observation) -> None:
    result = evaluate(QUIET, now)
    assert (result.status, result.quiet_since_ns) == ("quiet", now.monotonic_ns)


def test_exact_late_tolerance_keeps_continuity() -> None:
    assert evaluate(QUIET, snapshot(1830)).crossed_threshold


def test_confirmed_exit_and_fresh_registration() -> None:
    exited = evaluate(QUIET, replace(DUE, tree="exited", cpu={}))
    assert (exited.status, exited.quiet_since_ns) == ("exited", None)
    assert evaluate(exited, snapshot(1860)).quiet_since_ns == 1860 * SECOND


@pytest.mark.parametrize("bad_log", [LOG._replace(size=-1), LOG._replace(inode=-1)])
def test_invalid_evidence_keeps_independent_progress(bad_log: bp.FileMetadata) -> None:
    cpu = {**CPU, ROOT: bp.CpuTicks(-1, 90)}
    files = {**FILES, "log": bad_log}
    invalid = replace(DUE, cpu=cpu, files=files)
    broken = evaluate(QUIET, invalid)
    for result in (evaluate(None, invalid), broken):
        assert (result.status, result.quiet_since_ns) == ("unknown", None)
        assert (result.cpu_covered, result.files_covered) == (False, False)
    recovered = evaluate(broken, snapshot(1860))
    assert (recovered.status, recovered.quiet_since_ns) == ("unknown", 1860 * SECOND)
    cpu = {ROOT: CPU[ROOT], CHILD: bp.CpuTicks(100, 91)}
    now = replace(snapshot(1860), cpu=cpu, files={**FILES, "output": LOG})
    result = evaluate(broken, now)
    assert result.status == "active"
    assert (result.cpu_advance, result.files_changed) == ((CHILD,), ("output",))
    assert (result.cpu_covered, result.files_covered) == (False, False)
