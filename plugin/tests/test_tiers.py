"""Tests for capability tiers, canonical roles, and reversibility bounds."""

from __future__ import annotations

import pytest
from agent_runs.tiers import (
    DEFAULT_IRREVERSIBILITY,
    DEFAULT_ROLE,
    DEFAULT_TIER,
    TierTarget,
    is_read_only_role,
    parse_irreversibility,
    parse_role,
    parse_tier,
)


def test_parse_tier_normalizes_case() -> None:
    assert parse_tier("t1") == "T1"
    assert parse_tier("t2-light") == "T2-light"
    assert parse_tier("T2-BUILD") == "T2-build"
    assert parse_tier("t3") == "T3"
    assert DEFAULT_TIER == "T2-build"


def test_parse_tier_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="tier must be one of"):
        _ = parse_tier("T4")


def test_parse_role_canonical_enum() -> None:
    assert parse_role("XO") == "xo"
    assert parse_role("chief-engineer") == "chief-engineer"
    assert parse_role("researcher") == "researcher"
    assert parse_role("worker") == "worker"
    assert parse_role("reviewer") == "reviewer"
    assert DEFAULT_ROLE == "worker"
    with pytest.raises(ValueError, match="role must be one of"):
        _ = parse_role("research")


def test_parse_irreversibility_bounds() -> None:
    assert DEFAULT_IRREVERSIBILITY == 1
    assert parse_irreversibility(0) == 0
    assert parse_irreversibility("5") == 5
    for bad in (-1, 6, True, False, "high", "2.5"):
        with pytest.raises(ValueError, match="irreversibility"):
            _ = parse_irreversibility(bad)


def test_read_only_roles_and_tier_target() -> None:
    assert is_read_only_role("researcher")
    assert is_read_only_role("reviewer")
    assert is_read_only_role("chief-engineer")
    assert not is_read_only_role("worker")
    assert not is_read_only_role("xo")
    target = TierTarget(kind="claude", cli_args=("--model", "fable"))
    assert target.kind == "claude"
    assert target.cli_args == ("--model", "fable")
