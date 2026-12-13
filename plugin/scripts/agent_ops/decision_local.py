"""Record verified division dispositions for Sprawl and expired monitors."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, divisions, sprawl_approvals
from agent_ops.decision_briefs import EXPIRED_MONITOR_SCOPE, source_is_current
from agent_ops.decision_dialog import field
from agent_ops.decision_records import (
    has_provenance,
    list_decisions,
    open_question,
    path_for_decisions,
)
from agent_ops.divisions_match import match_local_division

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject

_MONITOR_CHECKS = "expired-monitor expired=true live-bindings=0 workload=0 units=0 effects=ledger-only hold=false"


def _verified(row: JsonObject, evidence: str, scope: str) -> bool:
    provenance = row.get("provenance")
    basis = field(provenance, "basis") if has_provenance(provenance) else ""
    monitor = scope == EXPIRED_MONITOR_SCOPE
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
        if not open_question(row) or not source_is_current(row):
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
