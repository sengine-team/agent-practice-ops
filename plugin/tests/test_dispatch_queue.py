"""Test dispatch queue persistence, release and concurrent draining."""

from __future__ import annotations

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from _dispatch_helpers import fake_herdr, init_repo
from _dispatch_queue_helpers import REMOTE as _REMOTE
from _dispatch_queue_helpers import entry as _entry
from _dispatch_queue_helpers import fix as _fix
from _dispatch_queue_helpers import host as _host
from _dispatch_queue_helpers import logs as _logs
from _dispatch_queue_helpers import meminfo as _meminfo
from _dispatch_queue_helpers import perm as _perm
from _dispatch_queue_helpers import result as _result
from agent_ops import (
    briefs,
    cli,
    dispatch_gate,
    dispatch_queue,
    dispatch_queue_drain,
    dispatch_worker,
    herdr_launch,
    offload,
    offload_policy,
    priority,
)
from agent_ops import dispatch_queue_store as store

if TYPE_CHECKING:
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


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
        '[priority]\ndata-workbench = "high"\nbooks = "low"\nbad = "urgent"\n',
        encoding="utf-8",
    )
    table = priority.load_table(config)
    assert table == {
        **priority.DEFAULT_DIVISION_PRIORITIES,
        "data-workbench": 0,
        "books": 2,
    }
    parents = {"public-domain": "books", "books": None}
    assert priority.rank_for("data-workbench", "public-domain", table, parents) == 0
    assert priority.rank_for("proofs", "public-domain", table, parents) == 2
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
    _ = dispatch_queue_drain.gated(dispatch_queue.options_for(entry, _perm), entry)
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


@pytest.mark.parametrize(
    "interrupt", ["after-claim", "before-removal", "after-removal"]
)
def test_single_admission_survives_queue_drain_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupt: str
) -> None:
    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 40.0)
    repo = init_repo(tmp_path)
    entry = replace(
        _entry("batch-red", 1.0),
        repo=str(repo),
        machine="local",
        kind="claude",
        scope="existing-module-fix",
        reserved_dispatch="d-20261221-0600-fade",
    )
    calls: list[list[str]] = []
    runner = fake_herdr(calls)

    def launch(opts: DispatchOptions, claimed: store.QueuedDispatch) -> DispatchResult:
        assert (
            claimed.reserved_dispatch
            == opts.reserved_dispatch
            == entry.reserved_dispatch
        )
        assert store.entries()[0].launching_pid == os.getpid()
        assert dispatch_queue.drain(_perm, launch=launch).skipped_locked
        assert store.enqueue(entry) == 0
        if interrupt == "after-claim":
            raise SystemExit(1)
        result = dispatch_gate.dispatch(opts, runner=runner, queued=claimed.id)
        assert result.dispatch_id == entry.reserved_dispatch
        return result

    remove = store.remove

    def interrupted_remove(ident: str) -> store.QueuedDispatch | None:
        if interrupt == "after-removal":
            _ = remove(ident)
        raise SystemExit(1)

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(store.enqueue, (entry, entry))) == [0, 1]
    with monkeypatch.context() as patches:
        patches.setattr(store, "remove", interrupted_remove)
        with pytest.raises(SystemExit):
            _ = dispatch_queue.drain(_perm, now=2.0, launch=launch)
    for _attempt in range(2):
        assert store.enqueue(entry) == 0
        drain = dispatch_queue.drain(_perm, now=700.0, launch=launch)
        assert not drain.started
        assert not drain.failed
    assert drain.waiting == int(interrupt != "after-removal")
    assert sum(call[:2] == ["agent", "start"] for call in calls) == (
        0 if interrupt == "after-claim" else 1
    )


def test_reserved_local_launches_overlap_in_queue_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Barrier

    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 64)
    together = Barrier(2, timeout=3)
    for i in (1, 2):
        folder = tmp_path / f"repo{i}"
        folder.mkdir()
        _ = store.enqueue(
            _entry(
                f"q-{i}",
                float(i),
                repo=str(folder),
                mode="investigate",
                machine="local",
            )
        )

    def start(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        _ = together.wait()
        return _result(opts, machine="local")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", start)
    result = dispatch_queue.drain(_perm, now=60)
    assert result.started == ("q-1", "q-2")
    assert result.waiting == 0
