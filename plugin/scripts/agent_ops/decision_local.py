"""Record owner answers and verified division dispositions."""

from __future__ import annotations

from pathlib import Path

from agent_ops import briefs, decision_briefs, divisions, sprawl_approvals
from agent_ops import decision_records as dr
from agent_ops.decision_answer_record import record_answer
from agent_ops.decision_dashboard_store import DashboardChoice as DashboardChoice
from agent_ops.decision_dashboard_store import (
    DashboardDecisionTarget as DashboardDecisionTarget,
)
from agent_ops.decision_dashboard_store import (
    DecisionSourceChanged as DecisionSourceChanged,
)
from agent_ops.decision_dashboard_store import (
    DecisionSourceUnavailable as DecisionSourceUnavailable,
)
from agent_ops.decision_dashboard_store import DecisionStore as DecisionStore
from agent_ops.decision_dialog import field
from agent_ops.divisions_match import match_local_division
from agent_ops.jsontypes import JsonObject

_CARVE_OUT_CHECKS = {
    "expired-monitor": "expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false",
    "dead-tmp-clean": "dead-tmp-clean path=/tmp/agent-ops open-handles=0 live-pid-ref=0 bound-sockets=0 min-ctime-min>=60",
}


def _verified(row: JsonObject, evidence: str, scope: str) -> bool:
    provenance = row.get("provenance")
    basis = field(provenance, "basis") if dr.has_provenance(provenance) else ""
    carve_out = _CARVE_OUT_CHECKS.get(scope)
    owner = field(row, "division")
    brief = briefs.find_info_brief(evidence, None if carve_out else owner)
    if brief is None or brief.division == "oversee":
        return False
    if not {field(row, "id"), carve_out or scope}.issubset(brief.summary.splitlines()):
        return False
    repo = Path(brief.repo)
    if carve_out is not None:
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
        basis in ("", "binding-rule")
        and repo.is_absolute()
        and sprawl_approvals.has_grant(repo, scope, owner)
    )


def record_local(
    key: str, evidence: str, scope: str, approval: JsonObject | None = None
) -> bool:
    """Record an owning lead's disposition without entering an owner answer."""
    path = dr.path_for_decisions()
    with divisions.file_lock(path):
        rows = dr.list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if not dr.open_question(row) or not decision_briefs.source_is_current(row):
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
    path = dr.path_for_decisions()
    with divisions.file_lock(path):
        rows = dr.list_decisions()
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None or row.get("kind") != "question":
            return "The decision record is not a question."
        if row.get("answer") is not None:
            reference = row.get("division_knowledge")
            same = row.get("answer") == answer and knowledge in ("", reference)
            return (
                ""
                if same
                else "The question already has an answer with different text or knowledge reference."
            )
        provenance = row.get("provenance")
        if (
            refusal := dr.question_refusal(row)
            or dr.answer_gate_refusal(provenance)
            or decision_briefs.current_source_refusal(row)
        ):
            return refusal
        if row.get("active") is not True and not evidence.strip():
            return "The question is not active. Supply --evidence for an exact prior owner ruling."
        record_answer(row, answer, now, evidence=evidence, knowledge=knowledge)
        divisions.write_json_list(path, rows)
    return ""


def close_completed(row: JsonObject, now: float) -> None:
    local = row.get("local_disposition")
    carve_out = (
        isinstance(local, JsonObject) and local.get("scope") in _CARVE_OUT_CHECKS
    )
    if (
        row.get("source") == "brief"
        and (row.get("acknowledged") is not None or carve_out)
        and row.get("cleared") is None
    ):
        _ = briefs.resolve_brief(field(row, "id"), now=now)
        row.update(cleared=now, active=False)
