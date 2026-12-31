"""Test dashboard indexing, queries and transactional refresh."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from agent_ops.dashboard_index import (
    CHECKPOINT_INTERVAL_SECONDS,
    WAL_SIZE_LIMIT_BYTES,
    DashboardIndex,
    DecodedLine,
    ModelRate,
    RateBook,
    SourceSpec,
    UsageFact,
    UsageQuery,
)
from agent_ops.usage_breakdowns import (
    ContextObservation,
    ModelUsage,
    SessionUsage,
    UsageTotals,
    group_context,
    group_usage,
)

AS_OF = 100_000
BUILD = UsageFact(
    event_id="build",
    occurred_at=AS_OF - 20,
    host="codex",
    division="practice",
    repo="repo",
    role="build",
    model="model-a",
    session_id="build-session",
    input_tokens=120_000,
    cached_input_tokens=20_000,
    output_tokens=10_000,
    calls=1,
    turns=1,
    context_tokens=120_000,
)
REVIEW = UsageFact(
    event_id="review",
    occurred_at=AS_OF - 3,
    host="claude",
    division="practice",
    repo="repo",
    role="review",
    model="model-a",
    session_id="review-session",
    input_tokens=10_000,
    output_tokens=0,
    calls=1,
    turns=1,
    context_tokens=10_000,
)


def test_complete_lines_decoder_state_rollback_and_rebuild(tmp_path):
    source = tmp_path / "events.jsonl"
    database = tmp_path / "usage.sqlite"
    first = b'{"event_id":"build"}\n'
    second = b'{"event_id":"review"}'
    source.write_bytes(first + second)
    states = []

    def decode(line, source_id, line_number, prior):
        states.append((source_id, line_number, prior))
        key = json.loads(line)["event_id"]
        if key == "invalid":
            raise ValueError("invalid fact")
        return DecodedLine(facts=({"build": BUILD, "review": REVIEW}[key],), state=key)

    spec = SourceSpec(source_id="source", path=source, decoder=decode)
    query = UsageQuery(group="role")
    with DashboardIndex(database) as index:
        result = index.ingest(spec, observed_at=AS_OF, max_complete_lines=1)
        assert not result.complete
        assert result.offset == len(first)
        assert index.source_status("source").decoder_state == "build"
    with DashboardIndex(database) as index:
        source.write_bytes(first + second + b'\n{"event_id":"invalid"}\n')
        with pytest.raises(ValueError, match="invalid fact"):
            index.ingest(spec, observed_at=AS_OF)
        assert index.source_status("source").offset == len(first)
        assert index.query_usage(query, as_of=AS_OF).totals.calls == 1
        source.write_bytes(first + second + b"\n" + second + b"\n")
        caught_up = index.ingest(spec, observed_at=AS_OF)
        assert not caught_up.replaced
        assert caught_up.complete
        assert index.source_status("source").decoder_state == "review"
        assert ("source", 2, "build") in states
        indexed = index.query_usage(query, as_of=AS_OF)
        assert [row.key for row in indexed.rows] == [("build",), ("review",)]
        assert indexed.totals.input_tokens == 130_000
        with sqlite3.connect(database) as connection:
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    with DashboardIndex(tmp_path / "rebuilt.sqlite") as rebuilt:
        rebuilt.ingest(spec, observed_at=AS_OF)
        assert rebuilt.query_usage(query, as_of=AS_OF) == indexed


def test_phase_one_usage_and_context_parity(tmp_path):
    sessions = (
        SessionUsage(
            host="codex",
            session_key="build-session",
            role="build",
            totals=UsageTotals(120_000, 10_000, 1),
            models=(ModelUsage("model-a", UsageTotals(120_000, 10_000, 1)),),
            context=(ContextObservation(turn_id="turn-a", input_tokens=120_000),),
        ),
        SessionUsage(
            host="claude",
            session_key="review-session",
            role="review",
            totals=UsageTotals(10_000, 0, 1),
            models=(ModelUsage("model-a", UsageTotals(10_000, 0, 1)),),
            context=(ContextObservation(turn_id="turn-b", input_tokens=10_000),),
        ),
    )
    rates = RateBook(
        version="fixture-v1",
        rates={
            "model-a": ModelRate(
                input_usd_micros_per_million=2_000_000,
                output_usd_micros_per_million=4_000_000,
                cached_input_usd_micros_per_million=500_000,
            ),
        },
    )
    exact_start = replace(
        BUILD, event_id="start", occurred_at=AS_OF - 21_600, division="boundary"
    )
    exact_end = replace(REVIEW, event_id="end", occurred_at=AS_OF, division="boundary")
    with DashboardIndex(tmp_path / "usage.sqlite", rate_book=rates) as index:
        index.replace_source(
            "feed", (BUILD, REVIEW, exact_start, exact_end), observed_at=AS_OF
        )
        usage = index.query_usage(
            UsageQuery(group="model", division="practice"), as_of=AS_OF
        )
        expected = {
            (row["host"], row["model"]): (
                row["input_tokens"],
                row["output_tokens"],
                row["model_calls"],
            )
            for row in group_usage(sessions)["by_model"]
        }
        result = {
            row.key: (
                row.metrics.input_tokens,
                row.metrics.output_tokens,
                row.metrics.calls,
            )
            for row in usage.rows
        }
        assert result == expected
        assert usage.rate_version == "fixture-v1"
        assert usage.totals.estimated_usd_micros == 270_000

        context = index.query_usage(
            UsageQuery(group="context", division="practice"), as_of=AS_OF
        )
        expected_context = group_context(sessions)
        assert context.totals.p50_input_tokens == expected_context["p50"]
        assert context.totals.p90_input_tokens == expected_context["p90"]
        assert context.top_sessions[0].session_id == "build-session"

        boundary = index.query_usage(
            UsageQuery(group="role", division="boundary", window="6h"), as_of=AS_OF
        )
        assert boundary.totals.calls == 1


def test_sidecar_activity_unscoped_plugin_and_unpriced_calls(tmp_path):
    sidecar = replace(
        BUILD,
        event_id="activity",
        input_tokens=None,
        output_tokens=None,
        cached_input_tokens=None,
        calls=None,
        turns=None,
        context_tokens=None,
        plugin="review",
        tool="Read",
    )
    with DashboardIndex(tmp_path / "usage.sqlite") as index:
        index.replace_source("feed", (BUILD,))
        index.replace_source("sidecar", (sidecar,))
        plugin = index.query_usage(UsageQuery(group="plugin"), as_of=AS_OF)
        assert plugin.rows[0].key == ("review", None)
        assert plugin.rows[0].metrics.invocations == 1
        assert plugin.rows[0].metrics.input_tokens is None
        tool = index.query_usage(UsageQuery(group="tool"), as_of=AS_OF)
        assert tool.rows[0].metrics.invocations == 1
        index.replace_source("sidecar", ())
        assert index.query_usage(UsageQuery(group="plugin"), as_of=AS_OF).rows == ()
        usage = index.query_usage(UsageQuery(group="role"), as_of=AS_OF)
        assert usage.totals.unpriced_calls == 1
        assert usage.totals.estimated_usd_micros is None


def test_warm_query_reads_last_commit_during_decoder_batch(tmp_path):
    source = tmp_path / "events.jsonl"
    source.write_text("review\n", encoding="utf-8")
    query = UsageQuery(group="role")
    with (
        DashboardIndex(tmp_path / "usage.sqlite") as index,
        ThreadPoolExecutor(max_workers=1) as readers,
    ):
        index.replace_source("first", (BUILD,))

        def decode(_line, _source_id, _number, _prior):
            last_commit = readers.submit(index.query_usage, query, as_of=AS_OF).result(
                timeout=3
            )
            assert last_commit.totals.calls == 1
            return DecodedLine(facts=(REVIEW,), state="complete")

        index.ingest(SourceSpec(source_id="second", path=source, decoder=decode))
        assert index.query_usage(query, as_of=AS_OF).totals.calls == 2


def test_replacement_restarts_at_zero_and_replaces_source_facts(tmp_path):
    source = tmp_path / "events.jsonl"
    replacement = tmp_path / "new.jsonl"
    source.write_text("build\n", encoding="utf-8")
    replacement.write_text("review\n", encoding="utf-8")

    def decode(line, _source, _number, prior):
        assert prior == ""
        fact = BUILD if line.strip() == "build" else REVIEW
        return DecodedLine(facts=(fact,), state=fact.event_id)

    spec = SourceSpec(source_id="feed", path=source, decoder=decode)
    query = UsageQuery(group="role")
    with DashboardIndex(tmp_path / "usage.sqlite") as index:
        index.ingest(spec)
        replacement.replace(source)
        assert index.ingest(spec).replaced
        checkpoint = index.source_status("feed")
        assert checkpoint.decoder_state == "review"
        assert checkpoint.line_number == 1
        assert [row.key for row in index.query_usage(query, as_of=AS_OF).rows] == [
            ("review",)
        ]
        index.replace_source("rotation-copy", (REVIEW,))
        assert index.query_usage(query, as_of=AS_OF).totals.calls == 1
        index.replace_source("feed", ())
        assert index.query_usage(query, as_of=AS_OF).totals.calls == 1


def test_wal_size_limit_and_checkpoint_hygiene(tmp_path):
    database = tmp_path / "usage.sqlite"
    wal = tmp_path / "usage.sqlite-wal"
    with DashboardIndex(database) as index:
        limit = index._connection.execute("PRAGMA journal_size_limit").fetchone()
        assert limit == (WAL_SIZE_LIMIT_BYTES,)
        index.replace_source("feed", (BUILD, REVIEW), observed_at=AS_OF)
        assert wal.exists()
        assert wal.stat().st_size > 0
        busy, log_frames, checkpointed = index.checkpoint("PASSIVE")
        assert (busy, log_frames >= checkpointed >= 0) == (0, True)
        index.replace_source("feed", (BUILD,), observed_at=AS_OF + 1)
        index._last_checkpoint -= CHECKPOINT_INTERVAL_SECONDS + 1.0
        index.refresh_sources((), (), observed_at=AS_OF + 2)
        assert wal.stat().st_size == 0
        with pytest.raises(ValueError, match="unsupported checkpoint mode"):
            index.checkpoint("INVALID")
    assert not wal.exists() or wal.stat().st_size == 0
