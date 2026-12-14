"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from agent_ops import authority, divisions
from agent_ops.decision_briefs import open_briefs, source_is_current
from agent_ops.decision_qualification import (
    GATE_DISPOSITIONS,
    GATE_REVIEW_FIELDS,
    PROVENANCE_BASES,
    PROVENANCE_FIELDS,
    DecisionRefusal,
    check_qualification,
    gate_disposition,
    gate_needs_lead,
    has_provenance,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject


__all__ = [
    "GATE_DISPOSITIONS",
    "GATE_REVIEW_FIELDS",
    "PROVENANCE_BASES",
    "PROVENANCE_FIELDS",
    "eligible",
    "gate_disposition",
    "gate_needs_lead",
    "has_provenance",
    "list_decisions",
    "open_question",
    "path_for_decisions",
    "qualify",
    "qualify_or_refuse",
    "record_answer",
    "record_answer_or_refuse",
]


def open_question(row: JsonObject | None) -> TypeGuard[JsonObject]:
    return (
        row is not None
        and row.get("kind") == "question"
        and row.get("answer") is None
        and row.get("cleared") is None
    )


def eligible(row: JsonObject) -> bool:
    return not (_question_refusal(row) or _answer_gate(row.get("provenance")))


def _question_refusal(row: JsonObject | None) -> str:
    if row is None or row.get("kind") != "question":
        return "The decision record is not a question."
    for name, label in (
        ("answer", "answered"),
        ("cleared", "cleared"),
        ("local_disposition", "locally disposed"),
    ):
        if row.get(name) is not None:
            return f"The question is already {label}."
    return ""


def _answer_gate(provenance: object) -> str:
    if not has_provenance(provenance):
        return "The question is not qualified. Run `agent-ops decisions qualify` first."
    disposition = gate_disposition(provenance)
    if disposition in ("authorized-route", "division-review"):
        return f"The {disposition} disposition sends the question to the owning lead."
    return ""


def path_for_decisions() -> Path:
    return divisions.state_path() / "decisions.json"


def list_decisions() -> list[JsonObject]:
    return divisions.read_json_list(path_for_decisions())


def qualify(key: str, provenance: JsonObject) -> bool:
    """Record the desk's disposition if the decision and provenance qualify."""
    try:
        qualify_or_refuse(key, provenance)
    except DecisionRefusal:
        return False
    return True


def qualify_or_refuse(key: str, provenance: JsonObject) -> None:
    """Record the desk's disposition or raise the reason for refusal."""
    check_qualification(provenance)
    needs_lead = gate_needs_lead(provenance)
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None and (row := open_briefs().get(key)) is not None:
            rows.append(row)
        if row is None:
            msg = "The question no longer has a decision record."
            raise DecisionRefusal(msg)
        if refusal := _question_refusal(row):
            raise DecisionRefusal(refusal)
        if not source_is_current(row):
            msg = "The source brief is no longer open at decision severity."
            raise DecisionRefusal(msg)
        if row.get("active") is True and eligible(row) and not needs_lead:
            if row.get("provenance") != provenance:
                msg = "The active question already has different provenance."
                raise DecisionRefusal(msg)
            return
        row["provenance"] = provenance
        divisions.write_json_list(path, rows)


def record_answer(
    key: str, answer: str, *, evidence: str = "", knowledge: str = "", now: float
) -> bool:
    """Record one owner reply, or an exact prior ruling with its evidence."""
    try:
        record_answer_or_refuse(
            key, answer, evidence=evidence, knowledge=knowledge, now=now
        )
    except DecisionRefusal:
        return False
    return True


def record_answer_or_refuse(
    key: str, answer: str, *, evidence: str = "", knowledge: str = "", now: float
) -> None:
    """Record an owner reply or prior ruling, raising the reason for refusal."""
    if not answer.strip():
        msg = "The owner reply is blank."
        raise DecisionRefusal(msg)
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None or row.get("kind") != "question":
            msg = "The decision record is not a question."
            raise DecisionRefusal(msg)
        if row.get("answer") is not None:
            if row.get("answer") == answer and (
                not knowledge or row.get("division_knowledge") == knowledge
            ):
                return
            msg = "The question already has a recorded answer or different knowledge reference."
            raise DecisionRefusal(msg)
        if refusal := _question_refusal(row) or _answer_gate(row.get("provenance")):
            raise DecisionRefusal(refusal)
        if not source_is_current(row):
            msg = "The source brief is no longer open at decision severity."
            raise DecisionRefusal(msg)
        if row.get("active") is not True and not evidence.strip():
            msg = "The question is not active. Supply --evidence for an exact prior owner ruling."
            raise DecisionRefusal(msg)
        row.update(answer=answer, answered=now, ruling_evidence=evidence)
        row["division_knowledge"] = knowledge
        row["approval"] = authority.owner_receipt(row.get("provenance"), evidence, now)
        divisions.write_json_list(path, rows)
