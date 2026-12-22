"""Test incremental transcript discovery, stamps and fact extraction."""

from __future__ import annotations

import json
import os
import tracemalloc
from dataclasses import replace

import pytest
from agent_ops import (
    dashboard_index_facts,
    dashboard_index_live,
    dashboard_index_stamps,
    dashboard_stored_sessions,
    dashboard_turn_facts,
    token_usage_refresh,
)
from agent_ops.dashboard_index import (
    DashboardIndex,
    UsageQuery,
)
from agent_ops.dashboard_index_facts import facts
from agent_ops.dashboard_index_live import UsageCollector
from agent_ops.dashboard_index_stamps import (
    RefreshSource,
    ScanContext,
    ScanResult,
    scan_sources,
)
from agent_ops.token_usage_store import save_session_record
from agent_ops.token_usage_types import (
    ParsedTranscript,
    SessionRecord,
    TurnUsage,
    session_key_for,
)
from agent_ops.usage_breakdown_values import TokenBuckets
from agent_ops.usage_breakdowns import (
    ContextObservation,
)
from agent_ops.usage_events import Activity, Prompt

AS_OF = 100_000


def _record(context_tokens: int) -> SessionRecord:
    return SessionRecord(
        session_key="session",
        host="codex",
        model="model-a",
        transcript_path="missing.jsonl",
        division="practice",
        repo="repo",
        run_id="run",
        unit_id="unit",
        mode="build",
        session_id="session",
        updated_at=AS_OF,
        turn_count=1,
        model_calls=1,
        cumulative=TokenBuckets(100_000, output=1),
        turns=(
            TurnUsage(
                1,
                TokenBuckets(100_000, output=1),
                model="model-a",
                timestamp=AS_OF - 1,
                context=ContextObservation(turn_id="turn", input_tokens=context_tokens),
            ),
        ),
    )


def test_live_collector_compacts_history_and_tracks_turn_context(tmp_path, monkeypatch):
    records = [_record(100_000)]

    def scanned(_root, context):
        record = records[0]
        return ScanResult(
            (
                RefreshSource(
                    record.session_key, facts(record), "session", str(context.now)
                ),
            ),
            frozenset((record.session_key,)),
        )

    monkeypatch.setattr(dashboard_index_live, "scan_sources", scanned)
    with DashboardIndex(tmp_path / "usage.sqlite") as index:
        collector = UsageCollector(index, tmp_path)
        collector.refresh(AS_OF)

        records[:] = [_record(200_000)]
        collector.refresh(AS_OF + 1)
        result = index.query_usage(
            UsageQuery(group="context", window="7d"), as_of=AS_OF + 1
        )
        assert result.top_sessions[0].peak_input_tokens == 200_000


def _source_for_streaming(tmp_path):
    source = tmp_path / "rollout-codex.jsonl"
    source.write_text(
        json.dumps(
            {
                "type": "token_usage_record",
                "timestamp": 1,
                "payload": {
                    "model": "model-a",
                    "turn_id": "turn",
                    "usage": {"input_tokens": 100_000, "output_tokens": 1},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(source, (1, 1))
    return source


def _saved_record(source, updated_at, division):
    base = _record(100_000)
    return replace(
        base,
        session_key=session_key_for("codex", str(source)),
        transcript_path=str(source),
        updated_at=updated_at,
        division=division,
    )


def _write_binding(root, source, updated_at, division):
    binding = root / "usage" / "bindings" / "binding.json"
    binding.parent.mkdir(parents=True)
    binding.write_text(
        json.dumps(
            {
                "host": "codex",
                "transcript_path": str(source),
                "division": division,
                "updated_at": updated_at,
            }
        ),
        encoding="utf-8",
    )


def test_streamed_sessions_keep_current_stored_record_over_binding(tmp_path):
    source = _source_for_streaming(tmp_path)
    save_session_record(_saved_record(source, 200, "stored"), tmp_path)
    _write_binding(tmp_path, source, 300, "binding")
    result = scan_sources(tmp_path, ScanContext(_NoCheckpoints(), 100, 300))
    fact = next(next(iter(result.changed)).facts)
    assert fact.division == "stored"


def test_streamed_sessions_do_not_retain_expired_stored_dedupe_keys(tmp_path):
    source = _source_for_streaming(tmp_path)
    save_session_record(_saved_record(source, 10, "stored"), tmp_path)
    for metadata in (tmp_path / "usage" / "sessions").glob("*.json"):
        os.utime(metadata, ns=(10_000_000_000, 10_000_000_000))
    _write_binding(tmp_path, source, 200, "binding")
    result = scan_sources(tmp_path, ScanContext(_NoCheckpoints(), 100, 200))
    fact = next(next(iter(result.changed)).facts)
    assert fact.division == "binding"


def test_metadata_stamp_keeps_old_binding_eligible_for_attribution_change(tmp_path):
    source = _source_for_streaming(tmp_path)
    _write_binding(tmp_path, source, 10, "old")
    binding = tmp_path / "usage" / "bindings" / "binding.json"
    os.utime(binding, ns=(200_000_000_000, 200_000_000_000))
    result = scan_sources(tmp_path, ScanContext(_NoCheckpoints(), 100, 200))
    fact = next(next(iter(result.changed)).facts)
    assert fact.division == "old"


def test_stored_record_rereads_missing_context(tmp_path, monkeypatch):
    source = _source_for_streaming(tmp_path)
    record = _saved_record(source, 200, "stored")
    without_context = replace(record, turns=(replace(record.turns[0], context=None),))
    save_session_record(without_context, tmp_path)
    calls = 0

    def parsed(_path, *, host=""):
        nonlocal calls
        calls += 1
        return ParsedTranscript(
            host=host,
            transcript_path=str(source),
            model=record.model,
            turns=record.turns,
            cumulative=record.cumulative,
        )

    monkeypatch.setattr(dashboard_index_facts.token_usage, "parse_transcript", parsed)
    result = scan_sources(tmp_path, ScanContext(_NoCheckpoints(), 100, 200))
    indexed = tuple(next(iter(result.changed)).facts)
    assert calls == 1
    assert any(fact.context_tokens == 100_000 for fact in indexed)


def test_facts_reuse_unchanged_activity_projection(tmp_path, monkeypatch):
    source = _source_for_streaming(tmp_path)
    record = _saved_record(source, 200, "stored")
    calls = 0

    def activity(_host, _path):
        nonlocal calls
        calls += 1
        return Activity(
            (Prompt(turn_id="turn", text="prompt", timestamp=AS_OF - 1),), ()
        )

    monkeypatch.setattr(dashboard_turn_facts, "read_activity", activity)
    _ = tuple(facts(record))
    _ = tuple(facts(record))
    assert calls == 1


class _NoCheckpoints:
    def fact_checkpoints(self, _lookup_keys):
        return {}


def _many_bound_sources(root, count):
    paths = []
    binding_dir = root / "usage" / "bindings"
    binding_dir.mkdir(parents=True)
    for number in range(count):
        source = root / f"session-{number}.jsonl"
        source.write_text(
            json.dumps(
                {
                    "type": "token_usage_record",
                    "timestamp": AS_OF - 1,
                    "payload": {
                        "model": "model-a",
                        "turn_id": f"turn-{number}",
                        "usage": {"input_tokens": 100_000, "output_tokens": 1},
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        os.utime(source, ns=(AS_OF * 1_000_000_000, AS_OF * 1_000_000_000))
        (binding_dir / f"{number}.json").write_text(
            json.dumps(
                {
                    "host": "codex",
                    "transcript_path": str(source),
                    "division": "practice",
                    "updated_at": AS_OF,
                }
            ),
            encoding="utf-8",
        )
        paths.append(source)
    return paths


def test_collector_reuses_persisted_stamps_without_parsing_unchanged_sources(
    tmp_path, monkeypatch
):
    sources = _many_bound_sources(tmp_path, 250)
    database = tmp_path / "usage.sqlite"
    original = token_usage_refresh.parse_transcript
    calls = 0

    def counted(path, *, host=""):
        nonlocal calls
        calls += 1
        return original(path, host=host)

    monkeypatch.setattr(token_usage_refresh, "parse_transcript", counted)
    with DashboardIndex(database) as initial:
        UsageCollector(initial, tmp_path).refresh(AS_OF)
    calls = 0
    with DashboardIndex(database) as index:
        collector = UsageCollector(index, tmp_path)
        tracemalloc.start()
        collector.refresh(AS_OF)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert calls == 0
        assert peak < 3_000_000

        sources[0].write_text(sources[0].read_text(encoding="utf-8"), encoding="utf-8")
        collector.refresh(AS_OF)
        assert calls <= 1
        incrementally_indexed = index.query_usage(UsageQuery(group="role"), as_of=AS_OF)
    with DashboardIndex(tmp_path / "rebuilt.sqlite") as rebuilt:
        UsageCollector(rebuilt, tmp_path).refresh(AS_OF)
        assert (
            rebuilt.query_usage(UsageQuery(group="role"), as_of=AS_OF)
            == incrementally_indexed
        )


def test_stored_sessions_skip_turn_decoding_when_generation_is_unchanged(
    tmp_path, monkeypatch
):
    source = _source_for_streaming(tmp_path)
    save_session_record(_saved_record(source, 200, "stored"), tmp_path)
    database = tmp_path / "usage.sqlite"
    with DashboardIndex(database) as index:
        collector = UsageCollector(index, tmp_path)
        collector.refresh(AS_OF)
        original = dashboard_stored_sessions.decode_session
        calls = 0

        def counted(raw):
            nonlocal calls
            calls += 1
            return original(raw)

        monkeypatch.setattr(dashboard_stored_sessions, "decode_session", counted)
        collector.refresh(AS_OF)
    assert calls == 0


def test_bindings_reuse_unchanged_metadata_projection(tmp_path, monkeypatch):
    source = _source_for_streaming(tmp_path)
    _write_binding(tmp_path, source, 200, "binding")
    database = tmp_path / "usage.sqlite"
    with DashboardIndex(database) as index:
        collector = UsageCollector(index, tmp_path)
        collector.refresh(AS_OF)
        original = dashboard_index_stamps.decode_binding
        calls = 0

        def counted(raw):
            nonlocal calls
            calls += 1
            return original(raw)

        monkeypatch.setattr(dashboard_index_stamps, "decode_binding", counted)
        collector.refresh(AS_OF)
    assert calls == 0


def test_scan_looks_up_checkpoints_once_for_all_candidates(tmp_path):
    _ = _many_bound_sources(tmp_path, 3)

    class Checkpoints:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def fact_checkpoints(self, lookup_keys):
            self.calls.append(tuple(lookup_keys))
            return {}

    checkpoints = Checkpoints()
    result = scan_sources(tmp_path, ScanContext(checkpoints, 100, AS_OF))
    _ = tuple(result.changed)
    assert len(checkpoints.calls) == 1
    assert len(checkpoints.calls[0]) == 3


def test_collector_consumes_changed_sources_before_removing_prior_sources(tmp_path):
    _ = _many_bound_sources(tmp_path, 2)
    database = tmp_path / "usage.sqlite"
    with DashboardIndex(database) as index:
        collector = UsageCollector(index, tmp_path)
        collector.refresh(AS_OF)
        collector.refresh(AS_OF)
        assert len(index.source_ids()) == 2


def test_stream_failure_rolls_back_facts_and_checkpoints(tmp_path, monkeypatch):
    paths = _many_bound_sources(tmp_path, 2)
    with DashboardIndex(tmp_path / "usage.sqlite") as index:
        collector = UsageCollector(index, tmp_path)
        collector.refresh(AS_OF)
        query = UsageQuery(group="role")
        before = index.query_usage(query, as_of=AS_OF)
        for path in paths:
            path.write_bytes(path.read_bytes().replace(b"100000", b"200000"))
        original = token_usage_refresh.parse_transcript

        def parse(path, *, host=""):
            if path == paths[1]:
                raise OSError("bad second source")
            return original(path, host=host)

        with monkeypatch.context() as patch:
            patch.setattr(token_usage_refresh, "parse_transcript", parse)
            with pytest.raises(OSError, match="bad second source"):
                collector.refresh(AS_OF)
        assert index.query_usage(query, as_of=AS_OF) == before
        collector.refresh(AS_OF)
        after = index.query_usage(query, as_of=AS_OF)
        assert after.totals.input_tokens == 400000
