"""The dispatch readers share only an unchanged generation."""

import json
import os
import time

from agent_ops import dispatch_registry
from agent_ops import dispatch_worktree_store as store

ROW = {
    "dispatch_id": "d1",
    "division": "practice",
    "repo": "repo",
    "worktree": "wt",
    "branch": "topic",
    "base_commit": "abc",
    "agent": "a",
    "created_at": 1,
    "status": "active",
}


def test_shared_read_and_finish(tmp_path, monkeypatch):
    path = tmp_path / "dispatch-worktrees.json"
    path.write_text(json.dumps([ROW]))
    seen = []

    def decode(row):
        seen.append(row)
        return store._decode(row)

    monkeypatch.setattr(store, "_registry", dispatch_registry.Registry(decode))
    observe = store.build_lifecycles(tmp_path)
    rows = store.load_worktrees(tmp_path)
    assert store.find_worktree("d1", tmp_path) is rows[0]
    rows.clear()
    assert len(store.load_worktrees(tmp_path)) == 1
    assert observe("d1", "wt", time.monotonic() + 5) == "active"
    assert observe("d1", "wt", 0) == "unknown"
    assert len(seen) == 1
    store.finish_records("d1", "failed", tmp_path)
    assert observe("d1", "wt", time.monotonic() + 5) == "inactive"
    assert store.find_worktree("d1", tmp_path).status == "failed"
    assert len(seen) == 2


def test_replacement_and_uncertain_observations(tmp_path):
    path = tmp_path / "dispatch-worktrees.json"
    observe = store.build_lifecycles(tmp_path)

    def status():
        return observe("d1", "wt", time.monotonic() + 5)

    assert status() == "unknown"
    path.write_text(json.dumps([ROW]))
    assert status() == "active"
    new = tmp_path / "new"
    new.write_text(json.dumps([{**ROW, "status": "failed"}]))
    os.utime(new, ns=(0, path.stat().st_mtime_ns))
    new.replace(path)
    assert status() == "inactive"
    for data in ([ROW, ROW], [ROW, False], [], {}):
        path.write_text(json.dumps(data))
        assert status() == "unknown"
    path.rename(new)
    new.write_text(json.dumps([ROW]))
    path.symlink_to(new)
    assert status() == "unknown"
