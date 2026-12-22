"""Every host is either covered by the owner-question guard or named as uncovered."""

from __future__ import annotations

from agent_ops import guards, guards_base, guards_question, hosts
from agent_ops.jsontypes import JsonObject


def test_every_host_is_covered_or_listed_uncovered() -> None:
    covered = set(guards_question.QUESTION_TOOLS)
    uncovered = set(guards_question.UNCOVERED_HOSTS)
    # Only the legacy Codex tool carries a decision ID. Async tools still route.
    assert covered & uncovered == {"codex"}
    assert covered | uncovered == set(hosts.HOSTS)
    assert set(guards_question.WORKER_ONLY_TOOLS) <= uncovered


def test_garden_note_names_exactly_the_uncovered_hosts() -> None:
    event = JsonObject(
        kind="guard-deny", guard="owner_question", code="worker", ts=10.0
    )
    lines = guards.garden_lines([event], 0.0)
    names = ", ".join(sorted(guards_question.UNCOVERED_HOSTS))
    assert lines[-1] == f"guards: owner-question guard does not cover {names} yet"


def test_garden_note_disappears_once_every_host_is_covered() -> None:
    event = JsonObject(kind="guard-deny", guard="g", code="c", ts=10.0)
    assert guards_base.garden_lines([event], 0.0, ()) == [
        "events: guard-deny [general] g/c x1"
    ]
