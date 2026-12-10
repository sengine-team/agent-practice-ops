"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import divisions
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from pathlib import Path

PROVENANCE_FIELDS = ("expert", "source", "action", "consequence", "recommendation")
PROVENANCE_BASES = ("binding-rule", "owner-record", "owner-choice")


def _has_provenance(value: object) -> bool:
    return (
        isinstance(value, JsonObject)
        and value.get("basis") in PROVENANCE_BASES
        and all(field(value, name).strip() for name in PROVENANCE_FIELDS)
    )


def eligible(row: JsonObject) -> bool:
    return (
        row.get("kind") == "question"
        and row.get("answer") is None
        and row.get("cleared") is None
        and _has_provenance(row.get("provenance"))
    )


def path_for_decisions() -> Path:
    return divisions.state_path() / "decisions.json"


def list_decisions() -> list[JsonObject]:
    return divisions.read_json_list(path_for_decisions())


def qualify(key: str, provenance: JsonObject) -> bool:
    """Record the desk's verified basis for escalating this dialog revision."""
    if not _has_provenance(provenance):
        return False
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if (
            row is None
            or row.get("kind") != "question"
            or row.get("answer") is not None
            or row.get("cleared") is not None
        ):
            return False
        if row.get("active") is True and eligible(row):
            return row.get("provenance") == provenance
        row["provenance"] = provenance
        divisions.write_json_list(path, rows)
    return True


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
        if not eligible(row) or (
            row.get("active") is not True and not evidence.strip()
        ):
            return False
        row.update(answer=answer, answered=now, ruling_evidence=evidence)
        row["division_knowledge"] = knowledge
        divisions.write_json_list(path, rows)
    return True
