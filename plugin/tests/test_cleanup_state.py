from __future__ import annotations

import json
import threading
import time
from typing import TYPE_CHECKING

from agent_ops import (
    cleanup,
    cleanup_events,
    cleanup_sessions,
    paths,
    runs,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

from cleanup_state_helpers import age as _age
from cleanup_state_helpers import aged as _aged
from cleanup_state_helpers import state as _state


def test_state_prune_dry_run_apply_and_keeps_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _state(tmp_path, monkeypatch)
    events = root / "events.jsonl"
    old = time.time() - 40 * 86400.0
    rows = (
        json.dumps({"ts": old, "kind": "old"}),
        json.dumps({"ts": time.time(), "kind": "new"}),
    )
    events.write_text("\n".join(rows) + "\n", encoding="utf-8")
    prompt = _aged(root / "prompts" / "old.md", "old prompt\n")
    preview = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=True, apply=False, state_dir=root)
    )
    assert (preview.dry_run, preview.state_removed >= 1) == (True, True)
    assert (events.read_text("utf-8").count("\n"), prompt.exists()) == (2, True)
    dispatch = _aged(root / "dispatches" / "d-old.json", "{}\n")
    runs_d = root / "runs"
    run_dir, live, missing = runs_d / "r-old", runs_d / "r-live", runs_d / "r-unknown"
    for folder, body in (
        (run_dir, '{"id":"r-old","status":"done"}'),
        (live, '{"id":"r-live","status":"running"}'),
        (missing, ""),
    ):
        folder.mkdir(parents=True)
        if body:
            (folder / "run.json").write_text(body, encoding="utf-8")
        _age(folder)
    garden = _aged(root / "garden" / "2020-01-01.md", "old digest\n")
    latest = _aged(root / "garden" / "latest.md", "keep\n")
    old_session = _aged(root / "sessions" / "old.json", "{}\n")
    fresh_session = root / "sessions" / "fresh.json"
    fresh_session.write_text("{}\n", encoding="utf-8")
    applied = cleanup.run_cleanup(
        cleanup.CleanupOptions(dry_run=False, apply=True, state_dir=root)
    )
    kept = events.read_text(encoding="utf-8")
    assert (applied.dry_run, "old" in kept, "new" in kept) == (False, False, True)
    checks = (
        dispatch,
        run_dir,
        live,
        missing,
        prompt,
        garden,
        latest,
        old_session,
        fresh_session,
    )
    assert [p.exists() for p in checks] == [
        False,
        False,
        True,
        True,
        False,
        False,
        True,
        False,
        True,
    ]


def test_host_sessions_dry_run_apply_and_keep_project_json(tmp_path: Path) -> None:
    home = tmp_path / "home"
    proj = home / ".claude" / "projects"
    old, recent, aged_json = (
        proj / "old.jsonl",
        proj / "recent.jsonl",
        proj / "keep.json",
    )
    aged_log = home / ".claude" / "logs" / "old.log"
    for path, text, aged in (
        (old, "old\n", True),
        (recent, "recent\n", False),
        (aged_json, "{}", True),
        (aged_log, "old\n", True),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if aged:
            _age(path)
    preview = cleanup_sessions.clean_host_sessions(
        retention_days=30.0, apply=False, home=home
    )
    assert (old.exists(), recent.exists(), bool(preview.removed)) == (True, True, True)
    cleanup_sessions.clean_host_sessions(retention_days=30.0, apply=True, home=home)
    assert [p.exists() for p in (old, recent, aged_json, aged_log)] == [
        False,
        True,
        True,
        False,
    ]


def test_events_prune_keeps_concurrent_appends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = paths.events_file()
    path.parent.mkdir(parents=True)
    old_row = json.dumps({"ts": time.time() - 40 * 86400.0, "kind": "old"}) + "\n"
    path.write_text(old_row, encoding="utf-8")

    def append() -> None:
        for index in range(40):
            runs.log_event("tick", n=index)

    worker = threading.Thread(target=append)
    worker.start()
    cleanup_events.prune_events(path, time.time() - 86400.0, apply=True)
    worker.join()
    text = path.read_text(encoding="utf-8")
    assert (text.count('"kind": "tick"'), "old" in text) == (40, False)


def test_event_stream_preserves_unknown_and_partial_records(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    kept = b'bad json\n{"ts":true}\n{"ts":2}\r\n{"ts":'
    original = b'{"ts":1}\n' + kept
    _ = path.write_bytes(original)
    assert cleanup_events.prune_events(path, 2, apply=False).removed == 1
    assert path.read_bytes() == original
    assert cleanup_events.prune_events(path, 2, apply=True).removed == 1
    assert path.read_bytes() == kept
    assert path.stat().st_mode & 0o777 == runs.FILE_MODE
    invalid = original + b"\xff"
    _ = path.write_bytes(invalid)
    assert cleanup_events.prune_events(path, 2, apply=True).removed == 0
    assert path.read_bytes() == invalid
