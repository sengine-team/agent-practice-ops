"""Index unchanged sessions without loading their persisted turn arrays."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    token_usage_freshness,
    token_usage_loader,
    token_usage_refresh,
    token_usage_store,
)
from agent_ops.token_usage_types import SessionRecord, TokenBuckets, TurnUsage

if TYPE_CHECKING:
    import pytest


def _record(source: Path, stamp: float) -> SessionRecord:
    turn = TurnUsage(1, TokenBuckets(10, 20, output=3))
    return SessionRecord(
        "stable-key",
        "codex",
        "model",
        str(source),
        "practice",
        "ops",
        "run",
        "",
        "build",
        "session",
        stamp,
        1,
        1,
        turn.buckets,
        (turn,),
    )


def test_short_window_skips_unchanged_old_turn_arrays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "state"
    source = tmp_path / "old.jsonl"
    _ = source.write_text('{"type":"token_usage_record"}\n', encoding="utf-8")
    os.utime(source, (10.0, 10.0))
    record = _record(source, 20.0)
    _ = token_usage_store.save_session_record(record, root)

    assert token_usage_loader.load_session_records(None, state_dir=root) == [record]
    cache = next((tmp_path / "cache").rglob("*.json"))
    indexed = json.loads(cache.read_text(encoding="utf-8"))
    assert "turns" not in cache.read_text(encoding="utf-8")
    assert indexed["sessions"]

    def no_decode(_: object) -> SessionRecord | None:
        raise AssertionError("old session turn array was decoded")

    monkeypatch.setattr(token_usage_loader, "decode_session", no_decode)
    assert token_usage_loader.load_session_records(30.0, state_dir=root) == []


def test_replaced_source_forces_a_fresh_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "state"
    source = tmp_path / "old.jsonl"
    _ = source.write_text('{"type":"token_usage_record"}\n', encoding="utf-8")
    os.utime(source, (10.0, 10.0))
    record = _record(source, 20.0)
    _ = token_usage_store.save_session_record(record, root)
    _ = token_usage_loader.load_session_records(None, state_dir=root)

    replacement = tmp_path / "replacement"
    _ = replacement.write_text("corrupt\n", encoding="utf-8")
    os.utime(replacement, (10.0, 10.0))
    replacement.replace(source)
    parsed = 0
    original = token_usage_refresh.parse_transcript

    def counted(path: Path, *, host: str = ""):
        nonlocal parsed
        parsed += 1
        return original(path, host=host)

    monkeypatch.setattr(token_usage_refresh, "parse_transcript", counted)
    assert token_usage_loader.load_session_records(30.0, state_dir=root) == []
    assert parsed == 1


def test_old_binding_does_not_reparse_a_proven_stale_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "state"
    source = tmp_path / "old.jsonl"
    _ = source.write_text('{"type":"token_usage_record"}\n', encoding="utf-8")
    os.utime(source, (10.0, 10.0))
    _ = token_usage_store.save_session_record(_record(source, 20.0), root)
    binding = root / "usage" / "bindings" / "old.json"
    binding.parent.mkdir(parents=True)
    _ = binding.write_text(
        json.dumps({"host": "codex", "transcript_path": str(source), "updated_at": 20}),
        encoding="utf-8",
    )
    _ = token_usage_loader.load_session_records(None, state_dir=root)
    monkeypatch.setattr(
        token_usage_refresh,
        "parse_transcript",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("parsed")),
    )
    assert token_usage_loader.load_session_records(30.0, state_dir=root) == []


def test_preserved_mtime_updates_turns_on_repeated_reports(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "state"
    source = tmp_path / "rollout-test.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    os.utime(source, (10, 10))
    record = _record(source, 20.0)
    token_usage_store.save_session_record(record, root)
    assert token_usage_loader.load_session_records(None, state_dir=root) == [record]
    fixture = Path(__file__).with_name("transcript_fixtures") / "codex_session.jsonl"
    source.write_bytes(fixture.read_bytes())
    os.utime(source, (10, 10))
    expected = token_usage_refresh.parse_transcript(source, host="codex")
    assert expected.turns != record.turns
    for _ in range(2):
        (updated,) = token_usage_loader.load_session_records(30, state_dir=root)
        assert updated.turns == expected.turns
        assert updated.cumulative == expected.cumulative


def test_new_grok_usage_file_supersedes_unchanged_updates(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    root = tmp_path / "state"
    events = tmp_path / "events.jsonl"
    updates = tmp_path / "updates.jsonl"
    updates.write_bytes(b"{}\n")
    os.utime(updates, (10, 10))
    record = replace(_record(events, 20.0), host="grok")
    token_usage_store.save_session_record(record, root)
    assert token_usage_loader.load_session_records(30, state_dir=root) == []
    usage = tmp_path / "usage.json"
    usage.write_bytes(
        (
            Path(__file__).with_name("transcript_fixtures") / "grok_usage.json"
        ).read_bytes()
    )
    os.utime(usage, (10, 10))
    (updated,) = token_usage_loader.load_session_records(30, state_dir=root)
    assert updated.transcript_path == str(usage)
    assert updated.cumulative.output == 700


def test_freshness_keeps_recent_sessions_and_prunes_deleted_files(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(token_usage_freshness, "_MAX_ENTRIES", 2)
    root = tmp_path / "state"
    saved = []
    for i in range(3):
        source = tmp_path / f"{i}.jsonl"
        source.write_bytes(b"{}\n")
        os.utime(source, (1, 1))
        saved.append(
            token_usage_store.save_session_record(
                replace(_record(source, 10 + i), session_key=str(i)), root
            )
        )

    def indexed():
        token_usage_loader.load_session_records(20, state_dir=root)
        return set(token_usage_freshness.Freshness(root / "usage").old)

    assert indexed() == {str(saved[1]), str(saved[2])}
    saved[2].unlink()
    assert indexed() == {str(saved[0]), str(saved[1])}
    saved[1].unlink()
    assert indexed() == {str(saved[0])}
