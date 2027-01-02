"""Unit tests and fault proofs for the deterministic hot-path perf budget."""

from __future__ import annotations

from tests.perf.hot_path_work import (
    COLD_EVENT_COUNT,
    WARM_CONFIG_READS,
    measure,
)


def test_hot_path_work_matches_exact_budget() -> None:
    counts = measure()
    assert counts == {
        "config.cold_parses": 1,
        "config.warm_parses": 0,
        "config.invalidated_parses": 1,
        "index.cold_lines_decoded": COLD_EVENT_COUNT,
        "index.warm_lines_decoded": 0,
        "index.append_lines_decoded": 1,
    }


def test_hot_path_counters_detect_cache_and_checkpoint_regressions() -> None:
    broken_cache = measure(force_cache_miss=True)
    assert broken_cache["config.warm_parses"] == WARM_CONFIG_READS

    broken_checkpoint = measure(force_replace=True)
    assert broken_checkpoint["index.warm_lines_decoded"] == COLD_EVENT_COUNT
