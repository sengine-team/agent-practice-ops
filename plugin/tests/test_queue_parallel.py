"""Use real queue claims and admission with a worker that never launches a pane."""

from collections import Counter
from dataclasses import replace
from threading import Barrier, Event

import pytest
from _dispatch_queue_helpers import entry, host, meminfo, perm, result
from agent_ops import (
    briefs,
    dispatch_gate,
    dispatch_queue,
    dispatch_worker,
    review_backpressure,
)
from agent_ops import dispatch_queue_store as store


def setup_queue(tmp_path, monkeypatch, limit):
    host(tmp_path, monkeypatch)
    meminfo(tmp_path, monkeypatch, 64)
    monkeypatch.setattr(
        dispatch_gate.dispatch_queue_hold, "check_request", lambda *_: ("", "")
    )
    monkeypatch.setattr(
        review_backpressure,
        "load_config",
        lambda: review_backpressure.BackpressureConfig(limit),
    )
    calls = Counter()

    def count(division, **_kw):
        calls[division] += 1
        return review_backpressure.PendingReviewCounts()

    monkeypatch.setattr(review_backpressure, "count_pending_review", count)
    return calls


@pytest.mark.parametrize(("limit", "same_repo"), [(1, False), (0, True)])
def test_independent_launch_passes_blocked_second_row(
    tmp_path, monkeypatch, limit, same_repo
):
    calls = setup_queue(tmp_path, monkeypatch, limit)
    for i, div in enumerate(("ap", "ap", "other")):
        repo = tmp_path / ("0" if i == 1 and same_repo else str(i))
        repo.mkdir(exist_ok=True)
        row = entry(
            f"q{i}",
            float(i),
            repo=str(repo),
            division=div,
            name=str(i),
            machine="local",
        )
        store.enqueue(replace(row, write_paths=(("src" if i == 0 else "src/lib.rs"),)))
    together = Barrier(2, timeout=4)
    done = Event()

    def start(opts, **_kw):
        if opts.name == "1":
            assert done.is_set()
        else:
            together.wait()
            if opts.name == "0":
                done.set()
        return result(opts, machine="local")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", start)
    assert dispatch_queue.drain(perm, now=90).started == ("q0", "q1", "q2")
    assert calls == ({"ap": 2, "other": 1} if limit else {})


def test_two_review_slots_are_used_in_one_division(tmp_path, monkeypatch):
    calls = setup_queue(tmp_path, monkeypatch, 2)
    for i in range(2):
        repo = tmp_path / str(i)
        repo.mkdir()
        store.enqueue(entry(f"q{i}", float(i), repo=str(repo), machine="local"))
    together = Barrier(2, timeout=4)

    def start(opts, **_kw):
        together.wait()
        return result(opts, machine="local")

    monkeypatch.setattr(dispatch_worker, "dispatch_worker", start)
    assert dispatch_queue.drain(perm, now=90).started == ("q0", "q1")
    assert calls == {"ap": 2}


def test_retry_uses_current_reason_for_list_and_brief():
    store.enqueue(entry("q", 1.0, reason="old hold"))

    def retry(opts, row):
        return result(opts, queued=row.id, policy_note="new hold")

    assert dispatch_queue.drain(perm, now=2000, launch=retry).waiting == 1
    (row,) = store.entries()
    assert (row.reason, row.last_reason, row.last_attempt_at) == (
        "old hold",
        "new hold",
        2000,
    )
    assert "new hold" in dispatch_queue.list_lines(2001)[0]
    assert "new hold" in briefs.list_briefs("ap")[0].summary


def test_busy_review_slot_is_rechecked_in_same_pass(tmp_path, monkeypatch):
    setup_queue(tmp_path, monkeypatch, 2)
    done = Event()
    together = Barrier(2, timeout=4)
    for i, div in enumerate(("ap", "ap", "other")):
        repo = tmp_path / str(i)
        repo.mkdir()
        store.enqueue(
            entry(
                f"q{i}",
                float(i),
                repo=str(repo),
                division=div,
                name=str(i),
                machine="local",
            )
        )

    def count(division, **_kw):
        return review_backpressure.PendingReviewCounts(
            open_review_briefs=1 if division == "ap" else 0
        )

    def launch(opts, **_kw):
        if opts.name == "1":
            assert done.is_set()
        else:
            together.wait()
            if opts.name == "0":
                done.set()
        return result(opts, machine="local")

    monkeypatch.setattr(review_backpressure, "count_pending_review", count)
    monkeypatch.setattr(dispatch_worker, "dispatch_worker", launch)
    assert dispatch_queue.drain(perm, now=90).started == ("q0", "q1", "q2")


def test_live_pause_supersedes_old_reason(monkeypatch):
    from agent_ops import preempt_admission

    store.enqueue(entry("q", 1, reason="RAM short"))
    monkeypatch.setattr(
        preempt_admission,
        "dispatch_holds",
        lambda: preempt_admission.DispatchHolds(2, frozenset({"ap"})),
    )
    assert "division paused" in dispatch_queue.list_lines(20)[0]
    assert store.entries()[0].reason == "RAM short"
