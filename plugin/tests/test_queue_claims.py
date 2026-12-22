"""Check queue overlap with real claims and a stand-in launch."""

from dataclasses import replace
from threading import Barrier, Event

import pytest
from _dispatch_queue_helpers import entry, host, meminfo, perm, result
from agent_ops import dispatch_gate, dispatch_queue, dispatch_worker
from agent_ops import dispatch_queue_store as store
from agent_ops.dispatch_queue_claims import Claims, claim


def test_conflict_index(tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    row = replace(
        entry("a", 1, repo=str(tmp_path)),
        write_paths=("src/lib",),
        plan=("p", "q"),
        unit=("a", "b"),
    )
    index = Claims([claim(row)])
    other = replace(
        row, repo=str(alias), plan=("p",), unit=("b",), write_paths=("src/library",)
    )
    assert not index.blocks(claim(other))
    assert index.blocks(claim(replace(other, unit=("a",))))
    for path in ("src", "src/lib", "src/lib/code", "other/../src", "invalid/*"):
        assert index.blocks(claim(replace(other, write_paths=(path,))))
    target = "d-20261221-0600-fade"
    index.add(claim(replace(row, reserved_dispatch=target)))
    assert index.blocks(claim(replace(other, repo="/another", supersedes=(target,))))


@pytest.mark.parametrize("recovery", [True, False])
def test_special_launch_waits_only_for_its_repository(tmp_path, monkeypatch, recovery):
    host(tmp_path, monkeypatch)
    meminfo(tmp_path, monkeypatch, 64)
    monkeypatch.setattr(
        dispatch_gate.dispatch_queue_hold, "check_request", lambda *_: ("", "")
    )
    for i in range(3):
        repo = tmp_path / ("a" if i < 2 else "b")
        repo.mkdir(exist_ok=True)
        row = replace(
            entry(
                f"q{i}",
                float(i),
                repo=str(repo),
                name=str(i),
                machine="local",
                division=f"div{i}",
            ),
            write_paths=(str(i),),
        )
        if i:
            target = f"d-20261221-0600-fad{i}"
            row = (
                replace(row, reserved_dispatch=target)
                if recovery
                else replace(row, supersedes=(target,))
            )
        store.enqueue(row)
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
