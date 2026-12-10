"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from pathlib import Path
from typing import TypeGuard

from agent_ops import briefs, divisions, sprawl_approvals
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

PROVENANCE_FIELDS = ("expert", "source", "action", "consequence", "recommendation")
PROVENANCE_BASES = ("binding-rule", "reserved-action", "owner-record", "owner-choice")


def _has_provenance(value: object) -> TypeGuard[JsonObject]:
    return (
        isinstance(value, JsonObject)
        and value.get("basis") in PROVENANCE_BASES
        and all(field(value, name).strip() for name in PROVENANCE_FIELDS)
    )


def _open_question(row: JsonObject | None) -> TypeGuard[JsonObject]:
    return (
        row is not None
        and row.get("kind") == "question"
        and row.get("answer") is None
        and row.get("cleared") is None
    )


def eligible(row: JsonObject) -> bool:
    return (
        _open_question(row)
        and row.get("local_disposition") is None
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
        if not _open_question(row) or row.get("local_disposition") is not None:
            return False
        if row.get("active") is True and eligible(row):
            return row.get("provenance") == provenance
        row["provenance"] = provenance
        divisions.write_json_list(path, rows)
    return True


def _local_evidence(key: str, evidence: str, scope: str, owner: str) -> bool:
    for brief in briefs.list_briefs(owner, include_resolved=True):
        if brief.id != evidence or brief.severity != "info":
            continue
        lines = brief.summary.splitlines()
        repo = Path(brief.repo)
        return (
            repo.is_absolute()
            and key in lines
            and scope in lines
            and sprawl_approvals.has_grant(repo, scope, owner)
        )
    return False


def record_local(key: str, evidence: str, scope: str) -> bool:
    """Close a Sprawl escalation backed by the owning lead's verified grant."""
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if not _open_question(row):
            return False
        provenance = row.get("provenance")
        if not _has_provenance(provenance) or provenance.get("basis") != "binding-rule":
            return False
        owner = field(row, "division")
        if owner == "oversee":
            return False
        if row.get("local_disposition") is not None:
            return row["local_disposition"] == {"brief": evidence, "scope": scope}
        if not _local_evidence(key, evidence, scope, owner):
            return False
        row.update(local_disposition={"brief": evidence, "scope": scope}, active=False)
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
