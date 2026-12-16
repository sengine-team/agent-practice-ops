"""Tests for RAM-based dispatch admission and the durable dispatch queue."""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, git, init_repo
from agent_ops import (
    admission,
    briefs,
    cli,
    dispatch_gate,
    dispatch_queue,
    dispatch_worker,
    divisions,
    herdr_launch,
    offload,
    offload_policy,
    priority,
)
from agent_ops import dispatch_queue_store as store

if TYPE_CHECKING:
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult

_HOST = """\
[worker_admission]
worker_ram_gib = 2
floor_gib = 13
"""

_REMOTE = """\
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


def _meminfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gib: float) -> None:
    path = tmp_path / "short-meminfo"
    _ = path.write_text(f"MemAvailable: {int(gib * 1024 * 1024)} kB\n")
    monkeypatch.setattr(dispatch_gate, "MEMINFO", path)


def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str = _HOST) -> Path:
    folder = tmp_path / "config" / "agent-practice"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "host.toml"
    _ = path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return path


def _perm(role: str, _rev: int, override: str | None) -> herdr_launch.PermSpec:
    return herdr_launch.PermSpec(override or "default", role)


def _logs(tmp_path: Path, machine: str) -> DispatchOptions:
    return dispatch_worker.DispatchOptions(
        str(tmp_path), "Read logs", "investigate", "claude", machine=machine
    )


def _fix(repo: Path, machine: str, task: str = "Fix it") -> DispatchOptions:
    return dispatch_worker.DispatchOptions(
        str(repo), task, "build", "claude", machine=machine, scope="existing-module-fix"
    )


def _entry(entry_id: str, queued_at: float, **extra: str) -> store.QueuedDispatch:
    return replace(
        store.QueuedDispatch(entry_id, queued_at, "/srv/repo", "Fix it", "build", "ap"),
        **extra,
    )


def test_limits_read_worker_ram_and_floor_and_ignore_the_old_reserve(
    tmp_path: Path,
) -> None:
    path = tmp_path / "host.toml"
    _ = path.write_text(_HOST, encoding="utf-8")
    limits = admission.load_limits(path)
    assert (limits.floor_gib, limits.worker_ram_gib) == (13, 2)
    _ = path.write_text(
        "[worker_admission]\nreserve_gib = 16\nreserve_ci_runs = 2\nfloor_gib = -5\n"
        "[build_queue]\nreserve_peak_gib = 11\n",
        encoding="utf-8",
    )
    assert admission.load_limits(path) == admission.AdmissionLimits()
    assert (
        admission.load_limits(tmp_path / "missing.toml") == admission.AdmissionLimits()
    )


def test_decide_counts_this_and_pending_workers() -> None:
    limits = admission.AdmissionLimits(worker_ram_gib=2, floor_gib=10)
    assert admission.decide(limits, 12.0).admitted
    assert not admission.decide(limits, 11.9).admitted
    assert not admission.decide(limits, 13.0, pending=1).admitted
    short = admission.decide(limits, 11.0)
    assert "short" in short.reason()
    assert "floor 10.0" in short.reason()
    assert admission.decide(limits, None).admitted


@pytest.mark.parametrize("mode", ["build", "investigate", "review", "garden", "docs"])
def test_every_mode_starts_its_session_without_a_ci_reserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _ = _host(tmp_path, monkeypatch, "")
    _meminfo(tmp_path, monkeypatch, 3.0)
    calls: list[list[str]] = []
    base = _logs(tmp_path, "local")
    opts = replace(base, mode=mode, scope="docs-only" if mode == "build" else "")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert not result.queued
    assert "needs 2.5 GiB (floor 2.0 + 1 x worker 0.5)" in result.policy_note


def test_mem_available_reads_meminfo(tmp_path: Path) -> None:
    path = tmp_path / "meminfo"
    _ = path.write_text("MemTotal: 2097152 kB\nMemAvailable: 1048576 kB\n")
    assert admission.mem_available_gib(path) == 1.0
    assert admission.mem_available_gib(tmp_path / "none") is None


def test_store_keeps_fifo_order_and_removes_by_id() -> None:
    assert store.enqueue(_entry("q-2", 20.0)) == 1
    assert store.enqueue(_entry("q-1", 10.0, name="first")) == 1
    assert [e.id for e in store.entries()] == ["q-1", "q-2"]
    removed = store.remove("q-1")
    assert removed is not None
    assert removed.name == "first"
    assert store.remove("q-1") is None
    assert [e.id for e in store.entries()] == ["q-2"]


def test_pending_launches_expire_after_window() -> None:
    seen: list[int] = []
    assert store.reserve_launch(100.0, 60.0, lambda n: not seen.append(n))
    assert store.reserve_launch(130.0, 60.0, lambda n: not seen.append(n))
    assert not store.reserve_launch(131.0, 60.0, lambda n: n < 2)
    assert seen == [0, 1]
    assert store.pending_launches(150.0, 60.0) == 2
    assert store.pending_launches(170.0, 60.0) == 1
    assert store.pending_launches(500.0, 60.0) == 0


def test_local_host_is_not_capped_by_worker_count(tmp_path: Path) -> None:
    local = offload.local_host(tmp_path)
    busy = offload.ProbeResult(True, 20.0, 20.0, 40, "")
    assert offload.over_cap(local, busy) == ""
    remote = offload.OffloadHost("desk", "desk.example", max_concurrent_workers=2)
    assert "max_concurrent_workers" in offload.over_cap(remote, busy)


def test_short_ram_queues_local_dispatch_with_its_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 14.0)
    repo = init_repo(tmp_path)
    monkeypatch.setattr(dispatch_worker, "duplicate_error", lambda _opts, _repo: "")
    calls: list[list[str]] = []
    opts = dispatch_worker.DispatchOptions(
        str(repo),
        "Fix the parser",
        "build",
        "claude",
        name="parser",
        machine="local",
        permissions_override="yolo",
        hold_reason="review before merge",
        supersedes="d-old",
        design="README.md",
    )
    result = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert result.queued
    assert not result.error
    assert result.policy_note.startswith(f"queued {result.queued} at position 1")
    assert "floor 13.0" in result.policy_note
    assert not [c for c in calls if c[:2] == ["agent", "start"]]
    (entry,) = store.entries()
    assert entry.repo == str(repo)
    assert (entry.mode, entry.kind, entry.name) == ("build", "claude", "parser")
    assert entry.division == result.division
    assert entry.permissions == "yolo"
    assert dispatch_queue.options_for(entry, _perm).hold_reason == opts.hold_reason
    assert entry.supersedes == dispatch_queue.options_for(entry, _perm).supersedes
    assert entry.task == opts.task
    assert dispatch_queue.options_for(entry, _perm).design == opts.design
    path = store.queue_file()
    state = json.loads(path.read_text(encoding="utf-8"))
    row = state["queue"][0]
    state["queue"].append(
        {**row, "id": "q-bad", "design": "", "design_required": False}
    )
    _ = path.write_text(json.dumps(state), encoding="utf-8")
    _ = git(repo, "rm", "README.md")
    _ = git(repo, "commit", "-m", "Remove the design")
    _meminfo(tmp_path, monkeypatch, 25.0)
    assert dispatch_queue.drain(_perm).failed == (entry.id, "q-bad")
    assert any("README.md" in b.summary for b in briefs.list_briefs(entry.division))


def test_roomy_ram_launches_and_counts_the_pending_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 16.0)
    calls: list[list[str]] = []
    opts = _logs(tmp_path, "local")
    first = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert not first.error
    assert not first.queued
    second = dispatch_gate.dispatch(opts, runner=fake_herdr(calls))
    assert second.queued


def test_waiting_queue_keeps_new_dispatches_behind_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _ = store.enqueue(_entry("q-old", 1.0))
    opts = _logs(tmp_path, "local")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr([]))
    assert result.policy_note.startswith(f"queued {result.queued} at position 2")


def test_interactive_and_release_bypass_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 1.0)
    base = dispatch_worker.DispatchOptions(
        str(tmp_path), "t", "build", "claude", scope="docs-only"
    )
    assert dispatch_gate._bypass(replace(base, interactive=True), "local")
    assert dispatch_gate._bypass(replace(base, mode="release"), "auto")
    assert dispatch_gate._bypass(base, "desk-a")
    assert not dispatch_gate._bypass(base, "auto")
    gate = dispatch_gate.check(False, _host(tmp_path, monkeypatch), queued=False, now=1)
    assert not gate.local_ok
    assert not gate.hold
    interactive = replace(base, interactive=True, machine="local")
    result = dispatch_gate.dispatch(interactive, runner=fake_herdr([]))
    assert not result.queued
    assert not result.error


def test_auto_placement_skips_local_when_ram_is_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch, _HOST + _REMOTE)
    idle = offload.ProbeResult(True, 1.0, 1.0, 0, "")
    monkeypatch.setattr(offload, "probe_host", lambda _host, _ssh=None: idle)
    monkeypatch.setattr(offload, "probe_local", lambda: idle)
    roomy = offload.placement("auto", "", "build", (tmp_path, True, False), False)
    assert not roomy.remote
    short = offload.placement("offload", "", "build", (tmp_path, True, False), False)
    assert short.remote
    assert short.host is not None
    assert short.host.name == "desk-a"


def test_auto_dispatch_queues_when_no_host_has_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    opts = _logs(tmp_path, "auto")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr([]))
    assert result.queued
    assert "no eligible offload host" in result.policy_note


def test_short_auto_dispatch_goes_to_offload_past_waiting_local_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    _ = store.enqueue(replace(_entry("q-local", 1.0), machine="local"))
    machines: list[str] = []

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        machines.append(opts.machine)
        return _result(opts, machine="desk-a")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    opts = _logs(tmp_path, "auto")
    result = dispatch_gate.dispatch(opts)
    assert machines == ["offload"]
    assert not result.queued
    assert store.pending_launches(time.time(), 600.0) == 0


def test_drained_entry_that_still_cannot_start_is_not_requeued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    _ = store.enqueue(_entry("q-1", 1.0))
    opts = dispatch_worker.DispatchOptions(
        str(tmp_path), "t", "build", "claude", machine="local", division="ap"
    )
    result = dispatch_gate.dispatch(
        replace(opts, legacy_build=True), runner=fake_herdr([]), queued="q-1"
    )
    assert result.queued == "q-1"
    assert "short" in result.policy_note
    assert [e.id for e in store.entries()] == ["q-1"]


def test_options_for_restores_the_original_request() -> None:
    entry = _entry(
        "q-1", 1.0, kind="codex", name="parser", permissions="yolo", model="gpt-x"
    )
    opts = dispatch_queue.options_for(entry, _perm)
    assert opts.repo == "/srv/repo"
    assert (opts.mode, opts.kind, opts.name) == ("build", "codex", "parser")
    assert opts.division == "ap"
    assert opts.model == "gpt-x"
    assert isinstance(opts.permissions, herdr_launch.PermSpec)
    assert opts.permissions.level == "yolo"


def test_duplicate_preflight_refuses_before_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2.0)
    monkeypatch.setattr(
        dispatch_worker, "duplicate_error", lambda _opts, _repo: "d-old overlaps"
    )
    result = dispatch_gate.dispatch(_logs(tmp_path, "local"))
    assert result.error == "d-old overlaps"
    assert not result.queued
    assert not store.entries()
    assert store.pending_launches(time.time(), 600.0) == 0


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--interactive"]])
def test_default_build_requires_design_or_scope_before_overlap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
) -> None:
    monkeypatch.setattr(
        dispatch_worker, "duplicate_error", lambda *_: pytest.fail("overlap checked")
    )
    assert (
        cli.main(
            ["dispatch", str(tmp_path), "Add a copy installer and service", *flags]
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "--design" in error
    assert "--scope" in error
    assert not store.entries()
    assert store.pending_launches(time.time(), 600.0) == 0


def test_design_lookup_uses_regular_nonempty_markdown_at_repo_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = init_repo(tmp_path)
    subdir = repo / "subdir"
    subdir.mkdir()
    (repo / "link.md").symlink_to("README.md")
    _ = (repo / "empty.md").write_text("")
    _ = (repo / "not-markdown.txt").write_text("text")
    _ = git(repo, "add", ".")
    _ = git(repo, "commit", "-m", "Invalid design fixtures")
    _ = (repo / "staged.md").write_text("# Staged only\n")
    _ = git(repo, "add", "staged.md")
    opts = dispatch_worker.DispatchOptions(
        str(subdir), "Add service", "build", "claude", machine="local"
    )
    for design in (
        "/README.md",
        "../README.md",
        "*.md",
        "link.md",
        "empty.md",
        "not-markdown.txt",
        "staged.md",
    ):
        assert "--design" in dispatch_gate.dispatch(replace(opts, design=design)).error

    def advance_head(_opts: DispatchOptions, _repo: Path) -> str:
        _ = git(repo, "rm", "README.md")
        _ = git(repo, "commit", "-m", "Advance HEAD before placement")
        return ""

    monkeypatch.setattr(dispatch_worker, "duplicate_error", advance_head)
    calls: list[list[str]] = []
    result = dispatch_gate.dispatch(
        replace(opts, design="README.md"), runner=fake_herdr(calls)
    )
    assert not result.error
    prompt = divisions.state_path() / "prompts" / f"dispatch-{result.dispatch_id}.md"
    assert "Build design: `README.md`" in prompt.read_text(encoding="utf-8")
    (worktree,) = (repo / ".worktrees").iterdir()
    assert (worktree / "README.md").is_file()


def _result(opts: DispatchOptions, **extra: str) -> DispatchResult:
    base = dispatch_worker.DispatchResult(
        "ao-x", Path(opts.repo), opts.division, "w1", "w1:p1", opts.mode, opts.kind
    )
    return replace(base, **extra)


def test_drain_marks_launching_first_and_goes_past_a_waiting_entry() -> None:
    for entry_id, at in (("q-1", 1.0), ("q-2", 2.0), ("q-3", 3.0)):
        _ = store.enqueue(_entry(entry_id, at))
    seen: list[tuple[str, int]] = []

    def launch(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
        (mark,) = [e.launching_pid for e in store.entries() if e.id == entry.id]
        seen.append((entry.id, mark))
        return _result(opts, queued=entry.id if entry.id == "q-2" else "")

    res = dispatch_queue.drain(_perm, now=60.0, launch=launch)
    assert res.started == ("q-1", "q-3")
    assert res.waiting == 1
    assert seen == [(q, os.getpid()) for q in ("q-1", "q-2", "q-3")]
    (left,) = store.entries()
    assert (left.id, left.launching_pid) == ("q-2", 0)
    titles = sorted(b.title for b in briefs.list_briefs("ap"))
    assert titles == ["Queued dispatch q-1 started", "Queued dispatch q-3 started"]


def _dead_pid() -> int:
    done = subprocess.Popen(["true"])
    _ = done.wait()
    return done.pid


def test_drain_briefs_an_interrupted_launch_once_and_never_relaunches() -> None:
    _ = store.enqueue(replace(_entry("q-dead", 1.0), launching_pid=_dead_pid()))
    live = replace(_entry("q-live", 2.0), launching_pid=os.getpid(), launching_at=50.0)
    _ = store.enqueue(live)
    seen: list[str] = []

    def launch(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
        seen.append(entry.id)
        return _result(opts)

    for _pass in range(2):
        res = dispatch_queue.drain(_perm, now=60.0, launch=launch)
        assert res.waiting == 2
    assert not seen
    (brief,) = briefs.list_briefs("ap")
    assert brief.title == "Queued dispatch q-dead launch was interrupted"
    assert brief.severity == "blocker"
    assert "will not be relaunched" in brief.summary
    gate = dispatch_gate.check(True, Path("/nonexistent"), queued=False, now=60.0)
    assert gate.waiting == 0


def test_cancel_refuses_a_live_launch_and_drops_an_interrupted_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = time.time()
    live = replace(_entry("q-1", now), launching_pid=os.getpid(), launching_at=now)
    _ = store.enqueue(live)
    _ = store.enqueue(replace(_entry("q-2", now), launching_pid=_dead_pid()))
    assert "(launching, pid" in "\n".join(dispatch_queue.list_lines(time.time()))
    assert cli.main(["dispatch-queue", "cancel", "q-1"]) == 1
    assert "is launching now" in capsys.readouterr().err
    assert cli.main(["dispatch-queue", "cancel", "q-2"]) == 0
    assert [e.id for e in store.entries()] == ["q-1"]


@pytest.mark.parametrize("body", ["{not json", '{"queue": [{"id": 3}]}'])
def test_corrupt_store_is_moved_aside_with_a_blocker(body: str) -> None:
    path = store.queue_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(body, encoding="utf-8")
    assert store.enqueue(_entry("q-new", 1.0)) == 1
    (aside,) = path.parent.glob("dispatch-queue.json.corrupt-*")
    assert aside.read_text(encoding="utf-8") == body
    assert [e.id for e in store.entries()] == ["q-new"]
    (brief,) = briefs.list_briefs("oversee")
    assert brief.severity == "blocker"
    assert str(aside) in brief.summary


def test_local_stamp_is_reserved_before_launch_and_dropped_unless_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 40.0)
    during: list[int] = []
    outcome: dict[str, str] = {}

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        during.append(store.pending_launches(time.time(), 600.0))
        return _result(opts, **outcome)

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    opts = _logs(tmp_path, "auto")
    for extra in ({"error": "herdr down"}, {"machine": "desk-a"}, {"machine": "local"}):
        outcome = extra
        _ = dispatch_gate.dispatch(opts)
    assert during == [1, 1, 1]
    assert store.pending_launches(time.time(), 600.0) == 1


def test_drain_skips_an_entry_cancelled_mid_pass() -> None:
    for entry_id, at in (("q-1", 1.0), ("q-2", 2.0)):
        _ = store.enqueue(_entry(entry_id, at))
    seen: list[str] = []

    def launch(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
        seen.append(entry.id)
        _ = store.remove("q-2")
        return _result(opts)

    res = dispatch_queue.drain(_perm, now=60.0, launch=launch)
    assert seen == ["q-1"]
    assert res.started == ("q-1",)
    assert res.waiting == 0


def test_drain_files_a_blocker_with_the_task_when_launch_fails() -> None:
    _ = store.enqueue(_entry("q-1", 1.0))

    def launch(opts: DispatchOptions, _entry: store.QueuedDispatch) -> DispatchResult:
        return _result(opts, error="herdr down")

    res = dispatch_queue.drain(_perm, now=60.0, launch=launch)
    assert res.failed == ("q-1",)
    assert not store.entries()
    (brief,) = briefs.list_briefs("ap")
    assert brief.severity == "blocker"
    assert "Task: Fix it" in brief.summary


def test_drain_briefs_a_long_wait_once() -> None:
    _ = store.enqueue(_entry("q-1", 0.0, reason="local RAM short"))

    def launch(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
        return _result(opts, queued=entry.id)

    later = dispatch_queue.LONG_WAIT_S + 60.0
    _ = dispatch_queue.drain(_perm, now=later, launch=launch)
    _ = dispatch_queue.drain(_perm, now=later + 120.0, launch=launch)
    (brief,) = briefs.list_briefs("ap")
    assert brief.title == "Dispatch q-1 queued 31 min"
    assert "dispatch-queue cancel q-1" in brief.summary


def test_cli_lists_and_cancels_queued_dispatches(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["dispatch-queue", "list"]) == 0
    assert "empty" in capsys.readouterr().out
    _ = store.enqueue(
        _entry("q-1", time.time(), name="parser", reason="local RAM short")
    )
    assert cli.main(["dispatch-queue", "list"]) == 0
    listed = capsys.readouterr().out
    assert "1. q-1 [normal] waited" in listed
    assert "name=parser" in listed
    assert "local RAM short" in listed
    assert cli.main(["dispatch-queue", "cancel", "q-1"]) == 0
    assert "cancelled q-1" in capsys.readouterr().out
    assert cli.main(["dispatch-queue", "cancel", "q-1"]) == 1
    assert not store.entries()


def test_priority_prefers_repo_then_division_then_parent(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    _ = config.write_text(
        '[priority]\nbook-workbench = "high"\nbooks = "low"\nbad = "urgent"\n',
        encoding="utf-8",
    )
    table = priority.load_table(config)
    assert table == {
        **priority.DEFAULT_DIVISION_PRIORITIES,
        "book-workbench": 0,
        "books": 2,
    }
    parents = {"public-domain": "books", "books": None}
    assert priority.rank_for("book-workbench", "public-domain", table, parents) == 0
    assert priority.rank_for("pgdp", "public-domain", table, parents) == 2
    assert priority.rank_for("other", "sys", table, parents) == priority.LEVELS["high"]
    assert (
        priority.rank_for("ops", "agent-practice", table, parents)
        == priority.LEVELS["high"]
    )
    assert priority.rank_for("other", "other-div", table, parents) == priority.NORMAL
    assert (
        priority.load_table(tmp_path / "missing.toml")
        == priority.DEFAULT_DIVISION_PRIORITIES
    )


def test_waiting_work_ages_up_one_level_per_half_hour() -> None:
    assert priority.effective(2, 0.0) == 2
    assert priority.effective(2, priority.AGING_S) == 1
    assert priority.effective(2, 5 * priority.AGING_S) == 0


def test_drain_starts_higher_priority_first() -> None:
    _ = store.enqueue(replace(_entry("q-low", 1.0), priority=2))
    _ = store.enqueue(replace(_entry("q-high", 50.0), priority=0))
    seen: list[str] = []

    def launch(opts: DispatchOptions, entry: store.QueuedDispatch) -> DispatchResult:
        seen.append(entry.id)
        return _result(opts)

    _ = dispatch_queue.drain(_perm, now=60.0, launch=launch)
    assert seen == ["q-high", "q-low"]


def test_high_priority_dispatch_passes_waiting_low_priority_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    folder = tmp_path / "config" / "agent-ops"
    folder.mkdir(parents=True)
    _ = (folder / "config.toml").write_text(
        f'[priority]\n{tmp_path.name} = "high"\n', encoding="utf-8"
    )
    _ = store.enqueue(replace(_entry("q-low", time.time()), priority=2))
    opts = _logs(tmp_path, "local")
    result = dispatch_gate.dispatch(opts, runner=fake_herdr([]))
    assert not result.queued
    assert not result.error
    assert "local RAM fits" in result.policy_note


def test_drain_restores_the_dispatching_shell_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, str] = {}

    def fake(
        opts: DispatchOptions,
        *,
        environ: dict[str, str],
        queued: str,
    ) -> DispatchResult:
        assert opts.legacy_build
        seen["models"] = environ.get("AGENT_OPS_CODEX_MODELS", "")
        seen["queued"] = queued
        return _result(opts)

    monkeypatch.setattr(dispatch_gate, "dispatch", fake)
    entry = replace(_entry("q-1", 1.0), env={"AGENT_OPS_CODEX_MODELS": "gpt-x"})
    _ = dispatch_queue._gated(dispatch_queue.options_for(entry, _perm), entry)
    assert seen == {"models": "gpt-x", "queued": "q-1"}


def test_auto_queues_when_local_cpu_is_capped_and_no_host_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        return _result(opts, error="no eligible offload host for workload 'build'")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    result = dispatch_gate.dispatch(_fix(tmp_path, "auto"))
    assert result.queued
    assert "no eligible offload host" in result.policy_note


def test_offload_is_a_reserved_host_name(tmp_path: Path) -> None:
    path = tmp_path / "host.toml"
    _ = path.write_text('[[offload]]\nname = "offload"\nssh_host = "x"\n')
    with pytest.raises(ValueError, match="reserved"):
        _ = offload.load_hosts(path)


def test_position_counts_only_work_that_starts_first() -> None:
    now = time.time()
    _ = store.enqueue(replace(_entry("q-low", now - 1), priority=2))
    assert store.enqueue(replace(_entry("q-high", now), priority=0)) == 1


def test_auto_without_any_capable_host_fails_instead_of_queueing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    hosts = offload.load_hosts(_host(tmp_path, monkeypatch, _REMOTE))
    with pytest.raises(ValueError, match="no offload host can take workload 'gpu'"):
        _ = offload.select_auto(hosts, "gpu", {})
    _ = _host(tmp_path, monkeypatch)

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        return _result(opts, error="no offload host can take workload 'gpu'")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    opts = _fix(tmp_path, "auto", "Render")
    for gib in (1.0, 1024.0):
        _meminfo(tmp_path, monkeypatch, gib)
        result = dispatch_gate.dispatch(opts)
        assert not result.queued
        assert result.error.startswith("no offload host can take")


def test_offload_mode_keeps_this_machine_as_a_later_fit_only() -> None:
    classes = ("build",)
    local = offload.OffloadHost("local", "", workload_classes=classes, local=True)
    remote = offload.OffloadHost(
        "desk-a",
        "desk-a.example",
        herdr_machine="desk-a-herdr",
        max_cpu_pct=50,
        workload_classes=classes,
        repo_root="/srv/work/app",
    )
    hosts = offload_policy.auto_candidates(offload.OFFLOAD_ONLY, local, (remote,))
    busy = offload.ProbeResult(True, 60.0, 10.0, 0, "")
    probes = {"local": offload.ProbeResult(True, 0.0, 0.0, 0, ""), "desk-a": busy}
    with pytest.raises(ValueError, match="no eligible offload host"):
        _ = offload.select_auto(hosts, "build", probes)


def test_auto_falls_back_to_local_when_no_offload_host_and_local_ram_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 25.0)
    machines: list[str] = []

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        machines.append(opts.machine)
        if opts.machine != "local":
            return _result(opts, error="no eligible offload host for workload 'build'")
        return _result(opts, machine="local")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    result = dispatch_gate.dispatch(_fix(tmp_path, "auto"))
    assert not result.queued
    assert not result.error
    assert result.machine == "local"
    assert machines == ["auto", "local"]
    assert "offload fallback to local" in result.policy_note
    assert store.pending_launches(time.time(), 600.0) == 1


def test_drain_launches_all_fitting_auto_entries_via_local_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch, "")
    _meminfo(tmp_path, monkeypatch, 25.0)
    for idx in range(1, 5):
        _ = store.enqueue(
            replace(
                _entry(f"q-{idx}", float(idx)),
                repo=str(tmp_path),
                machine="auto",
                kind="claude",
            )
        )
    path = store.queue_file()
    old_state = json.loads(path.read_text(encoding="utf-8"))
    for row in old_state["queue"]:
        for key in ("design", "scope"):
            del row[key]
    _ = path.write_text(json.dumps(old_state), encoding="utf-8")
    launched: list[str] = []

    def launch(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        if opts.machine != "local":
            return _result(opts, error="no eligible offload host for workload 'build'")
        launched.append(opts.machine)
        return _result(opts, machine="local")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    res = dispatch_queue.drain(_perm, now=60.0)
    assert res.started == ("q-1", "q-2", "q-3", "q-4")
    assert res.failed == ()
    assert res.waiting == 0
    assert launched == ["local", "local", "local", "local"]


def test_division_config_priority_and_cli_priority_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = tmp_path / "config.toml"
    _ = cfg.write_text(
        '[divisions.media]\npriority = "high"\n[divisions.sys]\npriority = "low"\n',
        encoding="utf-8",
    )
    table = priority.load_table(cfg)
    assert table["media"] == priority.LEVELS["high"]
    assert table["sys"] == priority.LEVELS["low"]
    assert table["agent-practice"] == priority.LEVELS["high"]

    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 1.0)
    opts = replace(_fix(tmp_path, "local", "Urgent"), priority="high")
    queued = dispatch_gate.dispatch(opts, runner=fake_herdr([]))
    assert queued.queued
    (entry,) = store.entries()
    assert entry.priority == priority.LEVELS["high"]

    assert cli.main(["dispatch-queue", "priority", entry.id, "low"]) == 0
    assert f"priority {entry.id} -> low" in capsys.readouterr().out
    (updated,) = store.entries()
    assert updated.priority == priority.LEVELS["low"]
    assert cli.main(["dispatch-queue", "priority", "q-missing", "high"]) == 1


def test_review_backpressure_pauses_and_resumes_stalled_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = _host(tmp_path, monkeypatch, "")
    _meminfo(tmp_path, monkeypatch, 25.0)
    cfg = tmp_path / "config/agent-ops/config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    _ = cfg.write_text("[backpressure]\nmax_pending_review = 1\n", encoding="utf-8")
    rev = briefs.add_brief(briefs.BriefInput("ap", "Rev", "p", "decision", "repo"))
    monkeypatch.setattr(
        dispatch_worker, "dispatch_worker", lambda o, **_k: _result(o, machine="local")
    )
    held = dispatch_gate.dispatch(replace(_fix(tmp_path, "local"), division="ap"))
    assert held.queued
    assert "review backpressure held ap: 1/1" in held.policy_note
    (entry,) = store.entries()
    assert dispatch_queue.options_for(entry, _perm).scope == "existing-module-fix"
    paused = dispatch_queue.drain(_perm, now=60.0)
    assert (paused.started, paused.waiting) == ((), 1)
    assert briefs.resolve_brief(rev.id) is not None
    assert dispatch_queue.drain(_perm, now=120.0).started == (entry.id,)
