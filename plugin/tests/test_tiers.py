"""Tests for capability tiers, canonical execution modes, and reversibility bounds."""

from __future__ import annotations

import pytest
from agent_ops.tiers import (
    DEFAULT_IRREVERSIBILITY,
    DEFAULT_MODE,
    DEFAULT_TIER,
    TierTarget,
    is_read_only_mode,
    parse_irreversibility,
    parse_mode,
    parse_tier,
)


def test_parse_tier_normalizes_case() -> None:
    assert parse_tier("t0-local") == "T0-local"
    assert parse_tier("t1") == "T1"
    assert parse_tier("t2-light") == "T2-light"
    assert parse_tier("T2-BUILD") == "T2-build"
    assert parse_tier("t3") == "T3"
    assert DEFAULT_TIER == "T2-build"


def test_parse_tier_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="tier must be one of"):
        _ = parse_tier("T4")


def test_parse_mode_canonical_verbs() -> None:
    assert parse_mode("ROUTE") == "route"
    assert parse_mode("plan") == "plan"
    assert parse_mode("consult") == "consult"
    assert parse_mode("research") == "research"
    assert parse_mode("build") == "build"
    assert parse_mode("review") == "review"
    assert DEFAULT_MODE == "build"
    for bad in ("researcher", "worker", "xo", "chief-engineer", "architect"):
        with pytest.raises(ValueError, match="mode must be one of"):
            _ = parse_mode(bad)


def test_parse_irreversibility_bounds() -> None:
    assert DEFAULT_IRREVERSIBILITY == 1
    assert parse_irreversibility(0) == 0
    assert parse_irreversibility("5") == 5
    for bad in (-1, 6, True, False, "high", "2.5"):
        with pytest.raises(ValueError, match="irreversibility"):
            _ = parse_irreversibility(bad)


def test_read_only_modes_and_tier_target() -> None:
    assert is_read_only_mode("research")
    assert is_read_only_mode("review")
    assert is_read_only_mode("consult")
    assert not is_read_only_mode("build")
    assert not is_read_only_mode("route")
    assert not is_read_only_mode("plan")
    target = TierTarget(kind="claude", cli_args=("--model", "fable"))
    assert target.kind == "claude"
    assert target.cli_args == ("--model", "fable")
