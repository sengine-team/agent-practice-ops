"""Record owner answers and verified division dispositions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import authority, briefs, decision_briefs, divisions, sprawl_approvals
from agent_ops.decision_dialog import field
from agent_ops.decision_records import (
    answer_gate_refusal,
    has_provenance,
    list_decisions,
    open_question,
    path_for_decisions,
    question_refusal,
)
from agent_ops.divisions_match import match_local_division

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

_MONITOR_CHECKS = "expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false"


def _verified(row: JsonObject, evidence: str, scope: str) -> bool:
    provenance = row.get("provenance")
    basis = field(provenance, "basis") if has_provenance(provenance) else ""
    monitor = scope == decision_briefs.EXPIRED_MONITOR_SCOPE
    owner = field(row, "division")
    brief = briefs.find_info_brief(evidence, None if monitor else owner)
    if brief is None or brief.division == "oversee":
        return False
    if not {field(row, "id"), _MONITOR_CHECKS if monitor else scope}.issubset(
        brief.summary.splitlines()
    ):
        return False
    repo = Path(brief.repo)
    if monitor:
        if (
            repo.is_absolute()
            and field(row, "repo") in (str(repo), repo.name)
            and (matched := match_local_division(repo, divisions.load_divisions()))
        ):
            owner = matched.name
        gate = (row.get("source"), basis)
        return (
            gate in (("brief", ""), ("brief", "reserved-action"))
            and brief.division == owner
        )
    return (
        basis == "binding-rule"
        and repo.is_absolute()
        and sprawl_approvals.has_grant(repo, scope, owner)
    )


def record_local(
    key: str, evidence: str, scope: str, approval: JsonObject | None = None
) -> bool:
    """Record an owning lead's disposition without entering an owner answer."""
    path = path_for_decisions()
    with divisions.file_lock(path):
        rows = list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if not open_question(row) or not decision_briefs.source_is_current(row):
            return False
        if row.get("local_disposition") is not None:
            return row["local_disposition"] == {"brief": evidence, "scope": scope}
        if not _verified(row, evidence, scope):
            return False
        row.update(local_disposition={"brief": evidence, "scope": scope}, active=False)
        if approval is not None:
            row["approval"] = approval
        divisions.write_json_list(path, rows)
    return True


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
        provenance = row.get("provenance")
        if (
            refusal := question_refusal(row)
            or answer_gate_refusal(provenance)
            or decision_briefs.current_source_refusal(row)
        ):
            return refusal
        if row.get("active") is not True and not evidence.strip():
            return "The question is not active. Supply --evidence for an exact prior owner ruling."
        row.update(answer=answer, answered=now, ruling_evidence=evidence)
        row["division_knowledge"] = knowledge
        row["approval"] = authority.owner_receipt(provenance, evidence, now)
        divisions.write_json_list(path, rows)
    return ""
