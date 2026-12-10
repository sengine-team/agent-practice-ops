"""Record division decisions backed by a scoped Sprawl grant."""

from __future__ import annotations

from pathlib import Path

from agent_ops import briefs, divisions, sprawl_approvals
from agent_ops.decision_briefs import source_is_current
from agent_ops.decision_dialog import field
from agent_ops.decision_records import (
    has_provenance,
    list_decisions,
    open_question,
    path_for_decisions,
)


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
        if not open_question(row) or not source_is_current(row):
            return False
        provenance = row.get("provenance")
        if not has_provenance(provenance) or provenance.get("basis") != "binding-rule":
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
