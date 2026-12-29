"""Check each built cause-key rule against the titles that producers file."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from agent_ops import garden_guardrails, handoffs
from agent_ops.brief_records import Brief
from agent_ops.consolidate_keys import brief_key, handoff_key
from agent_ops.garden_escalate import Entry
from agent_ops.handoff_records import Handoff

if TYPE_CHECKING:
    from pathlib import Path

_CLASS = "Class-Level Architecture Finding"
_BRIEF = Brief("b-1", "agent-practice", "Notice", "body", "info", 1)
_HANDOFF = Handoff(
    id="h-1", division="agent-practice", title="Notice", message="body", created=1
)


@pytest.mark.parametrize(
    ("first", "second", "other", "rule"),
    [
        (
            "Garden guardrail dispatched: events: 1 new error",
            "Garden guardrail dispatched: events: 2 new error",
            "Garden guardrail dispatched: events: 2 stalled run",
            "guardrail-dispatched",
        ),
        (
            "Ready-work check 1 disposition",
            "Ready-work check 2 disposition",
            "Ready-work check 2 escalation",
            "ready-work",
        ),
        ("Build 1 finished", "Build 2 finished", "Build 2 failed", "exact"),
    ],
)
def test_built_brief_rules_match_real_titles(
    first: str, second: str, other: str, rule: str
) -> None:
    key = brief_key(replace(_BRIEF, title=first))
    different = brief_key(replace(_BRIEF, id="b-3", title=other))

    assert key is not None
    assert key.rule == rule
    assert brief_key(replace(_BRIEF, id="b-2", title=second)) == key
    assert different is not None
    assert different.rule == rule
    assert different != key


@pytest.mark.parametrize(
    ("title", "first", "second", "other", "rule"),
    [
        (
            _CLASS,
            f"{_CLASS} [ap] '/repo' 'path:a.py' | commits 1111111",
            f"{_CLASS} [ap] '/repo' 'path:a.py' | commits 1111111, 2222222",
            f"{_CLASS} [ap] '/repo' 'path:b.py' | commits 1111111",
            "class-finding",
        ),
        ("Follow up", "Check run 1", "Check run 2", "Check build 2", "exact"),
    ],
)
def test_built_handoff_rules_match_real_titles(
    title: str, first: str, second: str, other: str, rule: str
) -> None:
    key = handoff_key(replace(_HANDOFF, title=title, message=first))
    different = handoff_key(replace(_HANDOFF, id="h-3", title=title, message=other))

    assert key is not None
    assert key.rule == rule
    assert handoff_key(replace(_HANDOFF, id="h-2", title=title, message=second)) == key
    assert different is not None
    assert different.rule == rule
    assert different != key


def _escalation(keys: tuple[str, ...], digest: Path) -> Handoff:
    rows = [Entry(key=key, text="seen", passes=1, first_seen=1.0) for key in keys]
    hid = garden_guardrails.queue_escalation_handoff(
        "agent-practice",
        rows,
        garden_guardrails.Level3Result([], []),
        digest,
        1.0,
    )
    assert hid is not None
    item = handoffs.find_handoff(hid)
    assert item is not None
    return item


def test_garden_escalation_rule_reads_the_produced_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    first = handoff_key(_escalation(("one", "two"), tmp_path / "first"))
    second = handoff_key(_escalation(("two", "one"), tmp_path / "second"))
    other = handoff_key(_escalation(("one", "three"), tmp_path / "third"))

    assert first is not None
    assert first.rule == "garden-escalation"
    assert second == first
    assert other is not None
    assert other.rule == first.rule
    assert other != first


@pytest.mark.parametrize("title", ["gate: pass d-1", "gate: fail d-1"])
def test_gate_briefs_have_no_key(title: str) -> None:
    assert brief_key(replace(_BRIEF, title=title)) is None


@pytest.mark.parametrize(
    "title",
    [
        "Refactor Sprawl debt in repo",
        "[low priority] Refactor Sprawl debt: accepted-debt in agent-practice",
    ],
)
def test_sprawl_intake_handoffs_have_no_key(title: str) -> None:
    item = replace(_HANDOFF, id="garden-sprawl-0", title=title)

    assert handoff_key(item) is None


def test_ready_work_cause_key_includes_fingerprint() -> None:
    first = replace(
        _BRIEF,
        title="Ready-work check fd15facb6963 disposition",
        summary="ready-work:agent-practice:fd15facb6963",
    )
    second = replace(
        first,
        title="Ready-work check ef86756e004e disposition",
        summary="ready-work:agent-practice:ef86756e004e",
    )
    assert brief_key(first) != brief_key(second)
    for keyless in (first, second):
        key = brief_key(replace(keyless, summary="body"))
        assert key is not None
        assert key.digest == "64e55b53fab95628a00ca5e8"
