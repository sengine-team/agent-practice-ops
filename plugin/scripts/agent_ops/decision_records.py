"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from agent_ops import authority, divisions
from agent_ops.decision_briefs import current_source_refusal, open_briefs
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path


PROVENANCE_FIELDS = ("expert", "source", "action", "consequence", "recommendation")
PROVENANCE_BASES = ("binding-rule", "reserved-action", "owner-record", "owner-choice")
GATE_REVIEW_FIELDS = ("lead_review", "authority", "equivalent_route")
GATE_DISPOSITIONS = ("authorized-route", "division-review", "owner-required")


def _missing_field(provenance: JsonObject, names: tuple[str, ...]) -> str:
    return next(
        (
            name.replace("_", "-")
            for name in names
            if not field(provenance, name).strip()
        ),
        "",
    )


def has_provenance(value: object) -> TypeGuard[JsonObject]:
    return (
        isinstance(value, JsonObject)
        and value.get("basis") in PROVENANCE_BASES
        and not _missing_field(value, PROVENANCE_FIELDS)
    )


def _has_gate_review(provenance: JsonObject) -> bool:
    return provenance.get("disposition") in GATE_DISPOSITIONS and not _missing_field(
        provenance, GATE_REVIEW_FIELDS
    )


def gate_disposition(value: object) -> str:
    """Return the gate disposition, sending unresolved legacy gates for review."""
    if not has_provenance(value) or value.get("basis") == "owner-choice":
        return ""
    return field(value, "disposition") if _has_gate_review(value) else "division-review"


def gate_needs_lead(provenance: object) -> bool:
    return gate_disposition(provenance) in ("authorized-route", "division-review")


def _qualification_refusal(provenance: JsonObject) -> str:
    if provenance.get("basis") not in PROVENANCE_BASES:
        return "Qualification requires a valid --basis."
    owner_choice = provenance.get("basis") == "owner-choice"
    required = (
        PROVENANCE_FIELDS if owner_choice else (*PROVENANCE_FIELDS, *GATE_REVIEW_FIELDS)
    )
    if missing := _missing_field(provenance, required):
        return f"Qualification requires a nonblank --{missing}."
    if owner_choice:
        return (
            ""
            if provenance.keys().isdisjoint((*GATE_REVIEW_FIELDS, "disposition"))
            else "--basis owner-choice cannot use approval gate fields."
        )
    return (
        ""
        if provenance.get("disposition") in GATE_DISPOSITIONS
        else "Approval gate qualification requires a valid --disposition."
    )


def open_question(row: JsonObject | None) -> TypeGuard[JsonObject]:
    return row is not None and not _question_refusal(row)


def eligible(row: JsonObject) -> bool:
    return not (_mutation_refusal(row) or _answer_gate(row.get("provenance")))


def _question_refusal(row: JsonObject) -> str:
    if row.get("kind") != "question":
        return "The decision record is not a question."
    if row.get("answer") is not None:
        return "The question is already answered."
    if row.get("cleared") is not None:
        return "The question is already cleared."
    return ""


def _mutation_refusal(row: JsonObject) -> str:
    local = "The question is already locally disposed."
    return _question_refusal(row) or (
        local if row.get("local_disposition") is not None else ""
    )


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
    return not qualify_refusal(key, provenance)


def qualify_refusal(key: str, provenance: JsonObject) -> str:
    """Record a qualification and report any refusal."""
    if refusal := _qualification_refusal(provenance):
        return refusal
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None:
            row = open_briefs().get(key)
            if row is None:
                return "The question no longer has a decision record."
            rows.append(row)
        if refusal := _mutation_refusal(row) or current_source_refusal(row):
            return refusal
        if (
            row.get("active") is True
            and eligible(row)
            and not gate_needs_lead(provenance)
        ):
            return (
                ""
                if row.get("provenance") == provenance
                else "The active question already has different provenance."
            )
        row["provenance"] = provenance
        divisions.write_json_list(path, rows)
    return ""


def record_answer(
    key: str, answer: str, *, evidence: str = "", knowledge: str = "", now: float
) -> bool:
    """Record one owner reply, or an exact prior ruling with its evidence."""
    return not answer_refusal(
        key, answer, evidence=evidence, knowledge=knowledge, now=now
    )


def answer_refusal(
    key: str, answer: str, *, evidence: str = "", knowledge: str = "", now: float
) -> str:
    """Record an owner reply or prior ruling and report any refusal."""
    if not answer.strip():
        return "The owner reply is blank."
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None or row.get("kind") != "question":
            return "The decision record is not a question."
        if row.get("answer") is not None:
            same = row.get("answer") == answer and (
                not knowledge or row.get("division_knowledge") == knowledge
            )
            return (
                ""
                if same
                else "The question already has an answer with different text or knowledge reference."
            )
        if (
            refusal := _mutation_refusal(row)
            or _answer_gate(row.get("provenance"))
            or current_source_refusal(row)
        ):
            return refusal
        if row.get("active") is not True and not evidence.strip():
            return "The question is not active. Supply --evidence for an exact prior owner ruling."
        row.update(answer=answer, answered=now, ruling_evidence=evidence)
        row["division_knowledge"] = knowledge
        row["approval"] = authority.owner_receipt(row.get("provenance"), evidence, now)
        divisions.write_json_list(path, rows)
    return ""
