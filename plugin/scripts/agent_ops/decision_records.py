"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from agent_ops import divisions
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
    for name in names:
        if not field(provenance, name).strip():
            return name.replace("_", "-")
    return ""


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
    if owner_choice and not provenance.keys().isdisjoint(
        (*GATE_REVIEW_FIELDS, "disposition")
    ):
        return "--basis owner-choice cannot use approval gate fields."
    if not owner_choice and provenance.get("disposition") not in GATE_DISPOSITIONS:
        return "Approval gate qualification requires a valid --disposition."
    return ""


def open_question(row: JsonObject | None) -> TypeGuard[JsonObject]:
    return row is not None and not question_refusal(row, check_local=False)


def eligible(row: JsonObject) -> bool:
    return not (question_refusal(row) or answer_gate_refusal(row.get("provenance")))


def question_refusal(row: JsonObject, *, check_local: bool = True) -> str:
    if row.get("kind") != "question":
        return "The decision record is not a question."
    if row.get("answer") is not None:
        return "The question is already answered."
    if row.get("cleared") is not None:
        return "The question is already cleared."
    if check_local and row.get("local_disposition") is not None:
        return "The question is already locally disposed."
    return ""


def answer_gate_refusal(provenance: object) -> str:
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
        if refusal := question_refusal(row) or current_source_refusal(row):
            return refusal
        if (
            row.get("active") is True
            and eligible(row)
            and not gate_needs_lead(provenance)
        ):
            if row.get("provenance") != provenance:
                return "The active question already has different provenance."
            return ""
        row["provenance"] = provenance
        divisions.write_json_list(path, rows)
    return ""
