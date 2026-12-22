"""Check each built cause-key rule against the titles that producers file."""

from __future__ import annotations

from dataclasses import replace

import pytest
from agent_ops.brief_records import Brief
from agent_ops.consolidate_keys import brief_key, handoff_key
from agent_ops.handoff_records import Handoff

_CLASS = "Class-Level Architecture Finding"
_BRIEF = Brief("b-1", "agent-practice", "Notice", "body", "info", 1)
_HANDOFF = Handoff(
    id="h-1", division="agent-practice", title="Notice", message="body", created=1
)


@pytest.mark.parametrize(
    ("first", "second", "rule"),
    [
        (
            "Garden guardrail dispatched: events: 1 new error",
            "Garden guardrail dispatched: events: 2 new error",
            "guardrail-dispatched",
        ),
        (
            "Ready-work check 1 disposition",
            "Ready-work check 2 disposition",
            "ready-work",
        ),
        ("Build 1 finished", "Build 2 finished", "exact"),
    ],
)
def test_built_brief_rules_match_real_titles(
    first: str, second: str, rule: str
) -> None:
    key = brief_key(replace(_BRIEF, title=first))

    assert key is not None
    assert key.rule == rule
    assert brief_key(replace(_BRIEF, id="b-2", title=second)) == key


@pytest.mark.parametrize(
    ("title", "first", "second", "rule"),
    [
        (
            _CLASS,
            f"{_CLASS} [ap] '/repo' 'path:a.py' | commits 1111111",
            f"{_CLASS} [ap] '/repo' 'path:a.py' | commits 1111111, 2222222",
            "class-finding",
        ),
        (
            "Garden escalation (2 L2, 0 L3)",
            "L2 (2): one; two\nDigest: /first",
            "L2 (2): two; one\nDigest: /second",
            "garden-escalation",
        ),
        ("Follow up", "Check run 1", "Check run 2", "exact"),
    ],
)
def test_built_handoff_rules_match_real_titles(
    title: str, first: str, second: str, rule: str
) -> None:
    key = handoff_key(replace(_HANDOFF, title=title, message=first))

    assert key is not None
    assert key.rule == rule
    assert handoff_key(replace(_HANDOFF, id="h-2", title=title, message=second)) == key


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
