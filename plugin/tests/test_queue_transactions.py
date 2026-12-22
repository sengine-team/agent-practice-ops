"""Check locked queue reads, updates and persisted values."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from _dispatch_queue_helpers import entry, host, meminfo
from agent_ops import dispatch_gate, dispatch_queue, dispatch_queue_mutations
from agent_ops import dispatch_queue_store as store


def test_noop_and_batch(monkeypatch):
    for key in ("a", "b"):
        store.enqueue(entry(key, 1))
    write = Mock(wraps=dispatch_queue_mutations.write)
    monkeypatch.setattr(dispatch_queue_mutations, "write", write)
    store.remove("unknown")
    store.mark("a", wait_briefed=False)
    assert store.set_priority("a", entry("a", 1).priority)
    write.assert_not_called()
    brief = Mock()
    monkeypatch.setattr(dispatch_queue, "_brief", brief)
    dispatch_queue._brief_long_waits(store.entries(), 4000)
    assert brief.call_count == 2
    write.assert_called_once()
    assert all(row.wait_briefed for row in store.entries())


def test_single_read_for_priority_and_ram(tmp_path, monkeypatch):
    config = host(tmp_path, monkeypatch)
    meminfo(tmp_path, monkeypatch, 64)
    store.enqueue(entry("a", 1))
    load = Mock(wraps=store._load)
    monkeypatch.setattr(store, "_load", load)
    check = dispatch_gate.check(True, config, queued=False, now=6)
    assert check.waiting == 1
    assert check.stamp is None
    load.assert_called_once()
    assert dispatch_gate.check(True, config, queued=True, now=6).stamp == 6


def test_isolated_request_values():
    row = replace(entry("a", 1), env={"NAME": "value"}, codex_config=["a=1"])
    store.enqueue(row)
    payload = row.to_json()
    payload["env"].clear()
    payload["codex_config"].clear()
    assert row.env
    assert row.codex_config
    assert store.entries() == (row,)


def test_only_delivered_notifications_marked_after_failure(monkeypatch):
    for key in ("a", "b", "c"):
        store.enqueue(entry(key, 1))
    brief = Mock(side_effect=[object(), OSError("interrupted")])
    monkeypatch.setattr(dispatch_queue, "_brief", brief)
    with pytest.raises(OSError, match="interrupted"):
        dispatch_queue._brief_long_waits(store.entries(), 4000)
    assert [row.id for row in store.entries() if row.wait_briefed] == ["a"]
