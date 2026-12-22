"""Decision evidence preview and concurrent owner-question duplicates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _decision_helpers import decision_command
from agent_ops import (
    briefs,
    decision_briefs,
    decision_duplicates,
    decision_queue,
    decision_records,
    divisions,
)
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    import pytest


def test_reconcile_is_read_only(capsys: pytest.CaptureFixture[str]) -> None:
    prior = briefs.add_brief(
        briefs.BriefInput("ap", "Gate", "Review", "decision"), now=10
    )
    source = briefs.add_brief(
        briefs.BriefInput("ap", "Done", f"Replaces {prior.id}.", "info"), now=11
    )
    _ = briefs.add_brief(
        briefs.BriefInput("ap", "Other", f"Replaces {prior.id}-other.", "info"), now=12
    )
    row = decision_briefs.open_briefs()[prior.id]
    row["active"] = False
    path = decision_records.path_for_decisions()
    store = briefs.briefs_dir() / "ap.json"
    divisions.write_json_list(path, [row])
    before = path.read_bytes(), store.read_bytes()
    command = decision_command(capsys)
    report = loads_object(command("reconcile", "--division", "ap", "--json"))
    assert report
    assert report["items"] == [
        {
            "id": prior.id,
            "division": "ap",
            "status": "review-evidence",
            "evidence": [source.id],
            "duplicate_of": None,
        }
    ]
    assert before == (path.read_bytes(), store.read_bytes())
    row["title"] = "changed"
    divisions.write_json_list(path, [row])
    assert "source-changed" in command("reconcile")
    row["active"] = True
    divisions.write_json_list(path, [row])
    assert "protected" in command("reconcile")
    divisions.write_json_list(
        path.parent / "merge-holds.json", [JsonObject(key=prior.id)]
    )
    assert "held" in command("reconcile")


def _question(key: str, seen: int) -> JsonObject:
    prov = JsonObject(
        basis="owner-choice",
        expert="lead",
        source="scope",
        action="choose",
        consequence="ship",
        recommendation="one",
    )
    prov["class"] = "owner-choice"
    return JsonObject(
        id=key,
        seen=seen,
        division="ap",
        kind="question",
        source="brief",
        title="Pick",
        summary="Which design?",
        repo="ops",
        provenance=prov,
    )


def test_duplicate_never_copies_answer_or_blocks_unrelated_work() -> None:
    primary, copy, other = (
        _question("b-one", 10),
        _question("b-copy", 11),
        _question("b-other", 11),
    )
    primary["active"] = True
    other["repo"] = "docs"
    path = decision_records.path_for_decisions()
    divisions.write_json_list(path, [copy, primary, other])
    assert "duplicates b-one" in decision_records.presentation_refusal(
        copy, "b-copy", active=False
    )
    primary.update(answer="one", answered=12, active=False, cleared=13)
    divisions.write_json_list(path, [primary, copy, other])
    decision_queue.promote()
    _, duplicate, different = decision_records.list_decisions()
    assert duplicate["active"] is False
    assert "answer" not in duplicate
    assert "approval" not in duplicate
    assert different["active"] is True
    fresh = _question("b-fresh", 15)
    divisions.write_json_list(path, [primary, copy, fresh])
    decision_queue.promote()
    assert decision_records.list_decisions()[-1]["active"] is True


def test_first_qualifying_answer_wins_even_out_of_order() -> None:
    answers = [_question(f"a{i}", 1) for i in range(4)]
    for row, at in zip(answers, (7, 5, 7, 12), strict=True):
        row.update(answer="chosen", answered=at)
    pending = [_question(f"q{i}", seen) for i, seen in enumerate((4, 7, 8, 13, 15))]
    pending[-1]["active"] = True
    copies = decision_duplicates.duplicates(
        answers + pending, lambda row: "answer" not in row
    )
    assert copies == {"q0": "a0", "q1": "a0", "q2": "a3", "q3": "q4"}
