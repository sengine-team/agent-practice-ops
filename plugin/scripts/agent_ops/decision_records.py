"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from agent_ops import authority, divisions
from agent_ops.decision_briefs import open_briefs, source_is_current
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

PROVENANCE_FIELDS = ("expert", "source", "action", "consequence", "recommendation")
PROVENANCE_BASES = ("binding-rule", "reserved-action", "owner-record", "owner-choice")
GATE_REVIEW_FIELDS = ("lead_review", "authority", "equivalent_route")
GATE_DISPOSITIONS = ("authorized-route", "division-review", "owner-required")


def has_provenance(value: object) -> TypeGuard[JsonObject]:
    return (
        isinstance(value, JsonObject)
        and value.get("basis") in PROVENANCE_BASES
        and all(field(value, name).strip() for name in PROVENANCE_FIELDS)
    )


def _has_gate_review(provenance: JsonObject) -> bool:
    return provenance.get("disposition") in GATE_DISPOSITIONS and all(
        field(provenance, name).strip() for name in GATE_REVIEW_FIELDS
    )


def gate_disposition(value: object) -> str:
    """Return the gate disposition, sending unresolved legacy gates for review."""
    if not has_provenance(value) or value.get("basis") == "owner-choice":
        return ""
    return field(value, "disposition") if _has_gate_review(value) else "division-review"


def gate_needs_lead(provenance: object) -> bool:
    return gate_disposition(provenance) in ("authorized-route", "division-review")


def open_question(row: JsonObject | None) -> TypeGuard[JsonObject]:
    return (
        row is not None
        and row.get("kind") == "question"
        and row.get("answer") is None
        and row.get("cleared") is None
    )


def eligible(row: JsonObject) -> bool:
    provenance = row.get("provenance")
    return (
        open_question(row)
        and row.get("local_disposition") is None
        and has_provenance(provenance)
        and not gate_needs_lead(provenance)
    )


def path_for_decisions() -> Path:
    return divisions.state_path() / "decisions.json"


def list_decisions() -> list[JsonObject]:
    return divisions.read_json_list(path_for_decisions())


def qualify(key: str, provenance: JsonObject) -> bool:
    """Record the desk's verified disposition for the current source."""
    if not _valid_qualification(provenance):
        return False
    needs_lead = gate_needs_lead(provenance)
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None and (row := open_briefs().get(key)) is not None:
            rows.append(row)
        if (
            not open_question(row)
            or row.get("local_disposition") is not None
            or not source_is_current(row)
        ):
            return False
        if row.get("active") is True and eligible(row) and not needs_lead:
            return row.get("provenance") == provenance
        row["provenance"] = provenance
        divisions.write_json_list(path, rows)
    return True


def _valid_qualification(provenance: JsonObject) -> bool:
    if not has_provenance(provenance):
        return False
    if provenance.get("basis") == "owner-choice":
        return provenance.keys().isdisjoint((*GATE_REVIEW_FIELDS, "disposition"))
    return _has_gate_review(provenance)


def record_answer(
    key: str, answer: str, *, evidence: str = "", knowledge: str = "", now: float
) -> bool:
    """Record one owner reply, or an exact prior ruling with its evidence."""
    if not answer.strip():
        return False
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None or row.get("kind") != "question":
            return False
        if row.get("answer") is not None:
            return row.get("answer") == answer and (
                not knowledge or row.get("division_knowledge") == knowledge
            )
        if (
            not eligible(row)
            or not source_is_current(row)
            or (row.get("active") is not True and not evidence.strip())
        ):
            return False
        row.update(answer=answer, answered=now, ruling_evidence=evidence)
        row["division_knowledge"] = knowledge
        row["approval"] = authority.owner_receipt(row.get("provenance"), evidence, now)
        divisions.write_json_list(path, rows)
    return True
