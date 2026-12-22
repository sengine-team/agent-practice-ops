"""Findings that garden escalation must never turn into guardrail work.

Add a row to ``SKIPPED`` for each new skip pattern; one test per case used to be
appended to ``test_garden_escalate.py`` and parallel workers collided there.
"""

from __future__ import annotations

import re

import pytest
from agent_ops import briefs, garden_escalate, garden_escalation_evidence, handoffs

_KEY = "a" * 64
SKIPPED = {
    "brief": "brief [ap] gate: pass d-1",
    "stale brief": "stale brief [ap] gate: pass d-1",
    "nightly review": (
        "knowledge-nightly-review (2026-12-18.md): VERDICT: CHECK - Review "
        "expanded cleanup authority."
    ),
    "owner question": (
        "herdr: blocked leader ovr-practice (wWQ:pN) — owner question: Agent Ops install"
    ),
    "interactive handoff": (
        "interactive: unfinished handoff first-charter-isolated-pilot "
        "(/state/prompts/handoff-int-first-charter-isolated-pilot.md)"
    ),
    "sprawl intake": (
        "agent-practice-docs: Sprawl intake for agent-practice: [low priority] "
        f"Refactor Sprawl debt in agent-practice-docs (garden-sprawl-{_KEY})"
    ),
}


@pytest.mark.parametrize("line", SKIPPED.values(), ids=SKIPPED.keys())
def test_skipped_finding_never_escalates(line: str) -> None:
    div = "agent-practice"
    for tick in range(5):
        assert garden_escalate.escalate(div, [line], now=1000.0 + tick * 7200) == []
    assert briefs.list_briefs(div) == []
    assert handoffs.list_handoffs(div) == []


def test_every_skip_pattern_has_an_example() -> None:
    alternatives = garden_escalation_evidence._SKIP_RE.pattern.split("|")
    missing = [
        alt
        for alt in alternatives
        if not any(re.match(alt, line) for line in SKIPPED.values())
    ]
    assert missing == []


def test_plan_unit_findings_keep_their_dedicated_escalation_path() -> None:
    line = "plan-unit-incomplete (agent-practice): docs/plans/a.md#u1"
    assert garden_escalation_evidence.skip_finding(line)
    assert garden_escalation_evidence.daily_findings([line]) == ()
    assert not garden_escalation_evidence.notifiable(line)
