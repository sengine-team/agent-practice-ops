"""Set the canonical owner answer fields shared by CLI and dashboard."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import authority, briefs, divisions, owner_direct
from agent_ops.decision_dialog import field
from agent_ops.decision_records import list_decisions, strict_rows
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Iterable

_DEFER_AUTHORITY_RE = re.compile(
    r"\bdefer[-:\s]+authority\b[:\s]+(b-[a-z0-9-]+)", re.IGNORECASE
)


def deferred_authority_brief_ids(texts: Iterable[str]) -> list[str]:
    """Extract unique brief IDs referenced by ``defer authority <brief-id>``."""
    found: list[str] = []
    for text in texts:
        for match in _DEFER_AUTHORITY_RE.finditer(text):
            bid = match.group(1)
            if bid not in found:
                found.append(bid)
    return found


@dataclass(frozen=True)
class Ruling:
    """What an answer rests on, and the session that recorded it when directed."""

    evidence: str = ""
    knowledge: str = ""
    direction: owner_direct.OwnerDirection | None = None


_NO_RULING = Ruling()
_DIRECTABLE = (
    "answer",
    "local_disposition",
    "provenance",
    "staff_choices",
    "tabled",
    "withdrawal",
)


def directable_state() -> list[tuple[object, ...]]:
    """The recorded fields that a directed decision command can write."""
    return [
        (row.get("id"), *(row.get(name) for name in _DIRECTABLE))
        for row in list_decisions()
        if any(row.get(name) is not None for name in _DIRECTABLE)
    ]


def record_answer(
    row: JsonObject, answer: str, now: float, ruling: Ruling = _NO_RULING
) -> None:
    approval = authority.owner_receipt(row.get("provenance"), ruling.evidence, now)
    owner_direct.attribute(approval, ruling.direction)
    row.update(
        answer=answer,
        answered=now,
        ruling_evidence=ruling.evidence,
        division_knowledge=ruling.knowledge,
        approval=approval,
    )


def table_question(row: JsonObject, desk: str, now: float) -> None:
    """Park the row and permanently advance its dashboard review revision."""
    previous = row.get("table_revision")
    version = previous + 1 if isinstance(previous, int) else 1
    row.update(tabled=now, tabled_desk=desk, table_revision=version, active=False)


def dashboard_disposition(row: JsonObject, action: JsonObject, *, now: float) -> None:
    """Record a dashboard close or defer as a native owner transition."""
    request_id = action.get("request_id")
    kind = action.get("action_kind")
    reason = action.get("reason")
    actor = action.get("actor")
    revision = action.get("source_revision")
    revision_id = action.get("revision_id")
    if not all(
        isinstance(value, str) and value.strip()
        for value in (request_id, kind, reason, actor, revision)
    ):
        raise ValueError("Dashboard disposition requires complete owner action data")
    assert isinstance(request_id, str)
    assert isinstance(kind, str)
    assert isinstance(reason, str)
    assert isinstance(actor, str)
    assert isinstance(revision, str)
    if not isinstance(revision_id, str) or not revision_id:
        revision_id = field(row, "revision_id") or field(row, "id")
    if actor != "owner" or kind not in ("decision.close", "decision.defer"):
        raise PermissionError("Dashboard disposition is not authorized")
    records = row.get("dashboard_dispositions")
    if records is None:
        records = JsonObject()
        row["dashboard_dispositions"] = records
    if not isinstance(records, JsonObject) or request_id in records:
        raise ValueError("Invalid dashboard disposition ledger")
    entry = JsonObject(
        action_kind=kind,
        reason=reason.strip(),
        actor=actor,
        owning_division=field(row, "division"),
        source_revision=revision,
        revision_id=revision_id,
        receipt=action.get("receipt"),
        handoff_id="",
        acknowledged=None,
    )
    if kind == "decision.close":
        row.update(cleared=now, active=False)
        entry["pending_brief_resolution"] = row.get("source") == "brief"
    else:
        desk = divisions.find_division(
            field(row, "division"), divisions.load_divisions()
        )
        if desk is None or desk.name != field(row, "division"):
            raise PermissionError("The decision has no current owning desk")
        table_question(row, desk.name, now)
    records[request_id] = entry


def resolve_dashboard_brief(row: JsonObject, request_id: str, now: float) -> bool:
    """Resolve the exact brief reviewed by a dashboard close, under its file lock."""
    from agent_ops.decision_briefs import brief_source, matches_reviewed_brief

    division = field(row, "division").replace("/", "_").strip() or "general"
    path = briefs.briefs_dir() / f"{division}.json"
    with divisions.file_lock(path):
        records = strict_rows(path)
        matches = [item for item in records if item.get("id") == row.get("id")]
        if len(matches) != 1:
            return False
        candidate = briefs.brief_from_json(matches[0])
        if candidate is None or candidate.severity != "decision":
            return False
        if candidate.resolved is not None:
            return matches[0].get("dashboard_closure_request") == request_id
        if not matches_reviewed_brief(row, brief_source(candidate)):
            return False
        matches[0].update(resolved=now, dashboard_closure_request=request_id)
        divisions.write_json_list(path, records)
    return True


def dashboard_closed_revision(row: JsonObject, revision_id: str) -> bool:
    """Whether a dashboard close retired this exact dialog revision."""
    dispositions = row.get("dashboard_dispositions")
    return (
        row.get("cleared") is not None
        and revision_id == field(row, "revision_id")
        and isinstance(dispositions, JsonObject)
        and any(
            isinstance(entry, JsonObject)
            and entry.get("action_kind") == "decision.close"
            and entry.get("revision_id") == revision_id
            for entry in dispositions.values()
        )
    )


def recovered_question_keys(rows: list[JsonObject]) -> set[str]:
    """Return decisions already handed to oversee recovery."""
    return {
        field(row, "semantic_key") or field(row, "id")
        for row in rows
        if any(
            row.get(f"{stage}-recovery-oversee_receipt")
            for stage in ("review", "review-gate", "review-authorized-route")
        )
    }
