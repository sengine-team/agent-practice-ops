"""Regression tests for token-usage runtime indexes."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import (
    token_session_match,
    token_usage_attribute,
    token_usage_completion,
    token_usage_store,
)
from agent_ops.token_usage_types import SessionRecord, TokenBuckets, TurnUsage

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _record(source: Path, run_id: str, session_id: str) -> SessionRecord:
    turn = TurnUsage(1, TokenBuckets(10, 5, output=2))
    return SessionRecord(
        f"key-{session_id}",
        "codex",
        "model",
        str(source),
        "practice",
        "ops",
        run_id,
        "",
        "build",
        session_id,
        1,
        1,
        1,
        turn.buckets,
        (turn,),
    )


def test_attribution_decodes_only_matching_turn_array(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    wanted = _record(tmp_path / "wanted.jsonl", "wanted", "one")
    other = _record(tmp_path / "other.jsonl", "other", "two")
    _ = token_usage_store.save_session_record(wanted, state)
    _ = token_usage_store.save_session_record(other, state)
    token_session_match.session_meta_cache.clear()
    decoded = 0
    original = token_session_match.decode_session

    def counted(raw: object) -> SessionRecord | None:
        nonlocal decoded
        decoded += 1
        return original(raw)

    monkeypatch.setattr(token_session_match, "decode_session", counted)
    assert token_usage_attribute._find_session("wanted", "", (), state) == wanted
    assert decoded == 1


def test_completion_index_handles_partial_suffix_and_rotation(tmp_path: Path) -> None:
    dest = tmp_path / "completions.jsonl"
    dest.write_text(
        json.dumps({"run_id": "one", "completed_kind": "dispatch"}) + "\n",
        encoding="utf-8",
    )
    assert token_usage_completion._has_dispatch_completion(dest, "one")
    with dest.open("a", encoding="utf-8") as stream:
        _ = stream.write('{"run_id":"partial"')
    assert token_usage_completion._has_dispatch_completion(dest, "one")
    with dest.open("a", encoding="utf-8") as stream:
        _ = stream.write(
            "\n" + json.dumps({"run_id": "two", "completed_kind": "dispatch"}) + "\n"
        )
    assert token_usage_completion._has_dispatch_completion(dest, "two")
    dest.replace(tmp_path / "completions.old")
    dest.write_text(
        json.dumps({"run_id": "replacement", "completed_kind": "dispatch"}) + "\n",
        encoding="utf-8",
    )
    assert token_usage_completion._has_dispatch_completion(dest, "replacement")
    assert not token_usage_completion._has_dispatch_completion(dest, "one")
    dest.write_bytes(b"")
    assert not token_usage_completion._has_dispatch_completion(dest, "replacement")


def test_retry_index_only_decodes_appended_rows(tmp_path, monkeypatch):
    dest = tmp_path / "log"
    dest.write_bytes(b'{"run_id":"a","completed_kind":"dispatch"}\n')
    assert token_usage_completion._has_dispatch_completion(dest, "a")
    decoded = []
    original = token_usage_completion.loads_object

    def counted(line):
        decoded.append(line)
        return original(line)

    monkeypatch.setattr(token_usage_completion, "loads_object", counted)
    assert token_usage_completion._has_dispatch_completion(dest, "a")
    with dest.open("ab") as stream:
        stream.write(b'{"run_id":"b","completed_kind":"dispatch"}')
    assert token_usage_completion._has_dispatch_completion(dest, "b")
    assert len(decoded) == 1


def test_unchanged_session_index_avoids_json_and_refreshes_replacement(
    tmp_path, monkeypatch
):
    record = _record(tmp_path / "log", "one", "same")
    token_usage_store.save_session_record(record, tmp_path)
    assert token_usage_attribute._find_session("other", "", (), tmp_path) is None
    with monkeypatch.context() as patch:

        def unexpected(_):
            raise AssertionError("reread unchanged nonmatching session")

        patch.setattr(token_session_match, "read_json_obj", unexpected)
        assert token_usage_attribute._find_session("other", "", (), tmp_path) is None
    replacement = _record(tmp_path / "log", "other", "same")
    token_usage_store.save_session_record(replacement, tmp_path)
    assert token_usage_attribute._find_session("other", "", (), tmp_path) == replacement
