"""Check queue storage, launch reservations, ordering and release receipts."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from _dispatch_queue_helpers import entry as _entry
from _dispatch_queue_helpers import host as _host
from _dispatch_queue_helpers import meminfo as _meminfo
from _dispatch_queue_helpers import perm as _perm
from _dispatch_queue_helpers import result as _result
from agent_ops import (
    briefs,
    dispatch_queue,
    dispatch_queue_launch,
    dispatch_worker,
    divisions,
    priority,
)
from agent_ops import dispatch_queue_store as store
from agent_ops.dispatch_queue_release import Release

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.dispatch_queue_launch import Launch
    from agent_ops.dispatch_worker import DispatchOptions, DispatchResult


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


def test_waiting_work_ages_up_one_level_per_half_hour() -> None:
    assert priority.effective(2, 0.0) == 2
    assert priority.effective(2, priority.AGING_S) == 1
    assert priority.effective(2, 5 * priority.AGING_S) == 0


def test_position_counts_only_work_that_starts_first() -> None:
    now = time.time()
    _ = store.enqueue(replace(_entry("q-low", now - 1), priority=2))
    assert store.enqueue(replace(_entry("q-high", now), priority=0)) == 1


def test_release_one_preserves_pause_and_other_queue_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_ops import division_pause
    from agent_ops.jsontypes import JsonObject

    _ = _host(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 90)
    pauses = divisions.state_path() / division_pause.STORE
    divisions.write_json_list(pauses, [JsonObject(division="ap", since=1.0)])
    for key in ("q-1", "q-2"):
        _ = store.enqueue(
            _entry(key, 2.0, mode="investigate", machine="local", repo=str(tmp_path))
        )
    first, second = store.entries()
    answer = dispatch_queue.release_one("q-1", "", _perm)
    store.mark("q-1", last_reason="current hold", last_attempt_at=4.0)
    assert dispatch_queue.release_one("q-1", "", _perm) == answer
    divisions.write_json_list(
        divisions.state_path() / "decisions.json",
        [
            JsonObject(
                id="b-1",
                division="ap",
                answer=answer,
                answered=3.0,
                approval=JsonObject(tier="owner"),
            )
        ],
    )
    seen: list[str] = []

    def worker(opts: DispatchOptions, **_kw: object) -> DispatchResult:
        with ThreadPoolExecutor(max_workers=1) as pool:
            attempt = pool.submit(dispatch_queue.release_one, "q-1", "b-1", _perm)
            with pytest.raises(ValueError, match="Drain already running"):
                _ = attempt.result(timeout=5)
        seen.append(opts.division)
        return _result(opts, dispatch_id="d-1")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", worker)
    with pytest.raises(ValueError, match="Missing current owner approval"):
        _ = dispatch_queue.release_one("q-2", "b-1", _perm)
    assert "Started only" in dispatch_queue.release_one("q-1", "b-1", _perm)
    assert seen == ["ap"]
    assert division_pause.paused() == {"ap"}
    assert store.entries() == (second,)
    assert store.enqueue(first) == 0
    with pytest.raises(ValueError, match="Expected one unclaimed queue item"):
        _ = dispatch_queue.release_one("q-1", "b-1", _perm)


def test_reset_launch_cannot_reuse_single_release() -> None:
    row = _entry("q-old", 1.0)
    _ = store.enqueue(row)
    release = Release(row, "b-approved")
    assert store.claim(row.id, 10, 2.0, release=release) == row
    store.mark(row.id, launching_pid=0, launching_at=0.0)
    assert store.claim(row.id, 11, 3.0, release=release) is None
    assert store.entries() == (row,)


@pytest.mark.parametrize(
    ("extra", "freed"),
    [({"error": "refused"}, True), ({"error": "lost", "pane": "w1:p1"}, False)],
)
def test_failed_single_release_frees_only_a_launch_that_never_started(
    monkeypatch: pytest.MonkeyPatch, extra: dict[str, str], freed: bool
) -> None:
    def launch(opts: DispatchOptions, _row: store.QueuedDispatch) -> DispatchResult:
        unlaunched = replace(_result(opts), workspace="", pane="")
        return replace(unlaunched, **extra)

    assert _release_launch(monkeypatch, launch) == "failed"
    (row,) = store.entries()
    assert row.launching_pid == (0 if freed else os.getpid())


def test_failed_single_release_keeps_another_launchs_reservation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def launch(opts: DispatchOptions, row: store.QueuedDispatch) -> DispatchResult:
        # A later process with the same PID has reserved the row since.
        store.mark(row.id, launching_at=999.0)
        return replace(_result(opts), workspace="", pane="", error="refused")

    assert _release_launch(monkeypatch, launch) == "failed"
    (row,) = store.entries()
    assert (row.launching_pid, row.launching_at) == (os.getpid(), 999.0)


@pytest.mark.parametrize("raises", [False, True])
def test_failed_single_release_keeps_an_unproven_launch(
    monkeypatch: pytest.MonkeyPatch, *, raises: bool
) -> None:
    def launch(opts: DispatchOptions, _row: store.QueuedDispatch) -> DispatchResult:
        if raises:
            raise ValueError("lost after the launch began")
        unlaunched = replace(_result(opts), workspace="", pane="")
        return replace(unlaunched, error="no brief", undelivered=True)

    assert _release_launch(monkeypatch, launch) == "failed"
    (row,) = store.entries()
    assert row.launching_pid == os.getpid()


def _release_launch(monkeypatch: pytest.MonkeyPatch, launch: Launch) -> str:
    _ = store.enqueue(_entry("q-1", 2.0))
    (row,) = store.entries()
    monkeypatch.setattr(dispatch_queue_launch, "_permitted", lambda *_a: True)
    release = Release(row, "b-1")
    return dispatch_queue_launch.launch_one(row, _perm, launch, 50.0, release=release)
