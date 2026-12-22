"""Executable acceptance cases for the frozen routing baseline."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from agent_ops import routing_baseline
from agent_ops.routing_baseline_pricing import Request, load_book, price
from agent_ops.routing_baseline_reconcile import cumulative_delta, event_tokens

if TYPE_CHECKING:
    from collections.abc import Iterator

RATES = Path(__file__).resolve().parents[1] / "config" / "routing-baseline-rates.json"
SCRIPTS = Path(routing_baseline.__file__).resolve().parents[1]


@pytest.fixture
def source(tmp_path: Path) -> Iterator[Path]:
    source = tmp_path / "source"
    source.mkdir()
    db = source / "dashboard.sqlite3"
    with closing(sqlite3.connect(db)) as live:
        _ = live.execute("PRAGMA journal_mode=WAL")
        _ = live.execute("PRAGMA wal_autocheckpoint=0")
        _ = live.execute(
            """CREATE TABLE usage_facts (
                event_id TEXT PRIMARY KEY, occurred_at REAL, host TEXT,
                role TEXT, division TEXT, session_id TEXT, input_tokens INTEGER,
                output_tokens INTEGER, calls INTEGER
            )"""
        )
        _ = live.executemany(
            "INSERT INTO usage_facts VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    "key:turn:1:model:0",
                    1797160020,
                    "codex",
                    "orchestration",
                    "oversee",
                    "session",
                    50,
                    10,
                    1,
                ),
                (
                    "key:turn:1:model:1",
                    1797160020,
                    "codex",
                    "orchestration",
                    "oversee",
                    "session",
                    35,
                    5,
                    1,
                ),
                (
                    "key:turn:1:tool:0",
                    1797160020,
                    "codex",
                    "orchestration",
                    "oversee",
                    "session",
                    1000,
                    1000,
                    None,
                ),
                (
                    "key:turn:2:model:0",
                    1797764820,
                    "codex",
                    "orchestration",
                    "oversee",
                    "session",
                    500,
                    500,
                    1,
                ),
            ],
        )
        live.commit()
        record = {
            "session_key": "key",
            "session_id": "session",
            "host": "codex",
            "completed_kind": "dispatch",
            "mode": "build",
            "run_id": "run",
            "updated_at": 1797160020,
            "cumulative": {"total_input": 85, "output": 15},
        }
        row = json.dumps(record).encode() + b"\n"
        past_end = json.dumps({**record, "updated_at": 1797764820}).encode() + b"\n"
        usage = source / "usage"
        usage.mkdir()
        _ = (usage / "completions.jsonl").write_bytes(row * 2 + past_end + b"!\n{")
        yield source


def _audit(root: Path, receipt: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_ops.routing_baseline",
            "audit",
            str(root),
            "--receipt",
            str(receipt),
        ],
        env={**os.environ, "PYTHONPATH": str(SCRIPTS)},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def test_replay_and_tamper_rejection(tmp_path: Path, source: Path) -> None:
    originals = {
        entry.relative_to(source): entry.read_bytes()
        for entry in source.rglob("*")
        if entry.is_file() and not entry.name.endswith("-shm")
    }
    capture = tmp_path / "capture"
    routing_baseline.freeze(capture, source, RATES, "fixture-host")
    receipt = capture / "receipt.json"
    before = {
        entry.relative_to(source): entry.read_bytes()
        for entry in source.rglob("*")
        if entry.is_file() and not entry.name.endswith("-shm")
    }
    assert before == originals
    assert not (capture / "dashboard.sqlite3-wal").exists()
    source.rename(tmp_path / "source-offline")
    try:
        first = _audit(capture, receipt)
        second = _audit(capture, receipt)
        assert first.returncode == second.returncode == 0
        assert first.stdout == second.stdout
        report = json.loads(first.stdout)
        raw = {"rows": 2, "known_tokens": 100, "unknown_token_rows": 0}
        assert report["usage_facts"] == dict.fromkeys(
            ("overall", "orchestration", "oversee"), raw
        )
        counts = report["completions"]
        assert counts["unknown"] == {"malformed_or_missing_time": 1}
        assert counts["groups"] == [
            {
                "kind": "dispatch",
                "mode": "build",
                "rows": 2,
                "distinct_runs": 1,
                "distinct_sessions": 1,
                "missing_run_ids": 0,
                "missing_session_keys": 0,
            }
        ]
        assert report["reconciliation"]["exact_duplicate_completion_rows"] == 1

        altered = tmp_path / "altered"
        _ = shutil.copytree(capture, altered)
        altered.chmod(0o700)
        prefix = altered / "completions.jsonl"
        prefix.chmod(0o600)
        content = prefix.read_bytes()
        _ = prefix.write_bytes(b"!" + content[1:])
        rejected = _audit(altered, receipt)
        assert rejected.returncode == 1
        assert rejected.stdout == ""
        assert "Frozen input differs from manifest" in rejected.stderr
        capture.chmod(0o700)
    finally:
        (tmp_path / "source-offline").rename(source)


def test_event_allocations_and_cumulative_boundaries() -> None:
    assert event_tokens((("a", 60), ("a", 60), ("b", 40))) == 100
    assert event_tokens((("a", 60), ("a", 40))) is None
    assert cumulative_delta((100, 100, 140), 0) == 140
    assert cumulative_delta((100, 140), 100) == 40
    assert cumulative_delta((100, 20, 40), 0) is None
    assert cumulative_delta((100, 140), None) is None


@pytest.mark.parametrize(
    "case",
    [
        (
            "gpt-6.3-astra",
            272000,
            ("cache_read", "cache_write_30m", "cache_write_12h"),
            (8000000, 400000, 10000000, 20000000, 40000000),
            (16000000, 800000, 20000000, 40000000, 60000000),
            False,
        ),
        (
            "gpt-6.2-sol",
            272000,
            ("cache_read", "cache_write_30m", "cache_write_12h"),
            (2000000, 100000, 2500000, 5000000, 10000000),
            (4000000, 200000, 5000000, 10000000, 15000000),
            False,
        ),
        (
            "gpt-6.1-terra",
            272000,
            ("cache_read", "cache_write_30m", "cache_write_12h"),
            (1000000, 50000, 1250000, 2500000, 5000000),
            (2000000, 100000, 2500000, 5000000, 7500000),
            False,
        ),
        (
            "gpt-6-luna",
            272000,
            ("cache_read", "cache_write_30m", "cache_write_12h"),
            (100000, 10000, 125000, 250000, 500000),
            (200000, 20000, 250000, 500000, 750000),
            False,
        ),
        (
            "claude-haiku-5-5",
            100000,
            ("cache_read", "cache_write_5m", "cache_write_1h"),
            (100000, 10000, 125000, 200000, 500000),
            (500000, 50000, 625000, 1000000, 2500000),
            False,
        ),
        (
            "grok-4.7",
            200000,
            ("cache_read",),
            (2000000, 500000, 6000000),
            (4000000, 1000000, 12000000),
            True,
        ),
    ],
)
def test_price_thresholds(
    case: tuple[str, int, tuple[str, ...], tuple[int, ...], tuple[int, ...], bool],
) -> None:
    model, threshold, buckets, short, long, inclusive = case
    book = load_book(RATES)
    for offset, expected in zip(
        (-1, 0, 1), (short, long if inclusive else short, long), strict=True
    ):
        prompt = threshold + offset
        counts = {
            "fresh": prompt - len(buckets),
            **dict.fromkeys(buckets, 1),
            "output": 3,
        }
        request = Request(
            model=model, rate_version=book.version, prompt_tokens=prompt, buckets=counts
        )
        charge = price(request, book)
        parts = {
            bucket: count * rate
            for (bucket, count), rate in zip(counts.items(), expected, strict=True)
        }
        assert charge.components == parts
        assert charge.usd_trillionths() == sum(parts.values())
        assert charge.comparison_components == {
            bucket: count * rate
            for (bucket, count), rate in zip(counts.items(), short, strict=True)
        }


def test_missing_cache_split_and_rates_stay_unknown() -> None:
    book = load_book(RATES)
    missing_split = Request(
        model="grok-4.7",
        rate_version=book.version,
        prompt_tokens=2,
        buckets={"fresh": 1, "output": 1},
    )
    missing_model = Request(
        model="unknown",
        rate_version=book.version,
        prompt_tokens=2,
        buckets={"fresh": 2, "output": 1},
    )
    assert price(missing_split, book).usd_trillionths() is None
    assert price(missing_model, book).usd_trillionths() is None
