"""Sprawl debt detection and stable handoff rendering without live queue writes."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest
from agent_ops.garden_sprawl import refactor_handoffs

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.garden_sprawl import RefactorHandoff

_TODAY = date(2026, 12, 15)
_EDGE = "agent_ops.source -> agent_ops.target : plugin/scripts/target.py"


def _config(repo: Path, cap: int | None = None) -> None:
    config = "[[module]]\nname = 'agent_ops.source'\n"
    if cap is not None:
        config += f"[guardrails]\nmax_accepted = {cap}\n"
    _ = (repo / "agent-practice-sprawl.toml").write_text(config, encoding="utf-8")


def _baseline(repo: Path, sections: dict[str, object]) -> Path:
    path = repo / ".agent-practice-sprawl/baseline.json"
    path.parent.mkdir(exist_ok=True)
    _ = path.write_text(
        json.dumps({"sections": sections, "version": 1}), encoding="utf-8"
    )
    return path


def _scan(
    repo: Path, *, today: date = _TODAY, report: str | None = None
) -> tuple[RefactorHandoff, ...]:
    return refactor_handoffs(repo, division="practice", today=today, check_json=report)


def test_unconfigured_and_unseeded_repos(tmp_path: Path) -> None:
    assert _scan(tmp_path) == ()
    _config(tmp_path, cap=0)
    assert _scan(tmp_path) == ()


@pytest.mark.parametrize(
    ("days", "priority"),
    [
        (90, "low"),
        (15, "low"),
        (14, "normal"),
        (8, "normal"),
        (7, "high"),
        (0, "high"),
        (-1, "high"),
    ],
)
def test_expiry_priority(tmp_path: Path, days: int, priority: str) -> None:
    _config(tmp_path)
    expiry = (_TODAY + timedelta(days=days)).isoformat()
    _ = _baseline(
        tmp_path,
        {"edges": {_EDGE: {"value": 1, "accepted": "2026-12-01", "expires": expiry}}},
    )
    (item,) = _scan(tmp_path)
    assert item.priority == priority
    assert item.kind == "accepted"
    assert item.division == "practice"
    assert item.repo == str(tmp_path)
    assert _EDGE in item.message
    assert expiry in item.message


def test_includes_non_edges_and_legacy_expiry_metadata(tmp_path: Path) -> None:
    _config(tmp_path)
    _ = _baseline(
        tmp_path,
        {
            "edges": {
                _EDGE: {"value": 1, "expires": "2027-02-20", "reason": "legacy grant"}
            },
            "functions": {"a.py::long": {"value": 90, "accepted": "2026-11-01"}},
            "smells": {
                "a.py:12": {"value": 1},
                "a.py:15": {"value": 1, "expires": "2027-02-20"},
            },
        },
    )
    legacy, undated = _scan(tmp_path)
    assert "legacy grant" in legacy.message
    assert "functions/a.py::long" in undated.title
    assert "No expiry is recorded" in undated.message
    assert legacy.priority == undated.priority == "low"


@pytest.mark.parametrize(
    ("cap", "count", "expected"),
    [
        (None, 15, []),
        (None, 16, ["normal"]),
        (5, 3, ["normal"]),
        (5, 5, ["high"]),
        (5, 6, ["high"]),
        (0, 1, ["high"]),
    ],
)
def test_cap_uses_sprawl_acceptance_count(
    tmp_path: Path, cap: int | None, count: int, expected: list[str]
) -> None:
    _config(tmp_path, cap)
    accepted = {"value": 1, "accepted": "2026-11-01", "expires": "2026-12-01"}
    _ = _baseline(
        tmp_path,
        {
            "edges": {
                **{str(index): accepted for index in range(count)},
                "legacy": {"expires": "2027-02-20"},
            },
            "exceptions": {"separate cap": accepted},
        },
    )
    cap_items = [item for item in _scan(tmp_path) if item.kind == "accepted-cap"]
    assert [item.priority for item in cap_items] == expected
    if expected:
        assert f"{count} of {20 if cap is None else cap}" in cap_items[0].message


def test_dedup_key_survives_priority_and_order_changes(tmp_path: Path) -> None:
    _config(tmp_path)
    entry = {"accepted": "2026-12-01", "expires": "2027-01-01"}
    _ = _baseline(tmp_path, {"edges": {"second": entry, "first": entry}})
    before = _scan(tmp_path)
    _ = _baseline(tmp_path, {"edges": {"first": entry, "second": entry}})
    assert _scan(tmp_path) == before
    after = _scan(tmp_path, today=date(2026, 12, 30))
    assert [item.dedup_key for item in before] == [item.dedup_key for item in after]
    assert len({item.dedup_key for item in before}) == 2
    assert [item.priority for item in after] == ["high", "high"]
    other = refactor_handoffs(tmp_path, division="other", today=_TODAY, check_json=None)
    assert {item.dedup_key for item in other}.isdisjoint(
        item.dedup_key for item in before
    )


def test_only_actionable_redesign_findings_make_handoffs(tmp_path: Path) -> None:
    _config(tmp_path)
    due = {
        "kind": "redesign-due",
        "identity": "agent_ops.source",
        "severity": "fail",
        "detail": "budget_lines raised on 2026-10-01 and 2026-10-31, within 30 days: redesign due",
    }
    report = json.dumps(
        {
            "findings": [
                due,
                due,
                {**due, "identity": "history", "severity": "warn"},
                {
                    **due,
                    "identity": "docs/plans/refactor.md",
                    "detail": "malformed approval line",
                },
                {**due, "kind": "redesign-approval"},
            ]
        }
    )
    (item,) = _scan(tmp_path, report=report)
    assert item.kind == "redesign-due"
    assert item.priority == "high"
    assert "2026-10-31" in item.message
    assert "agent_ops.source" in item.title


def test_malformed_input_is_visible(tmp_path: Path) -> None:
    _config(tmp_path)
    with pytest.raises(ValueError, match="findings array"):
        _ = _scan(tmp_path, report="{}")
    _ = _baseline(tmp_path, {"edges": []})
    with pytest.raises(ValueError, match="edges must be an object"):
        _ = _scan(tmp_path)
