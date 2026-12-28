"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeGuard

from agent_ops import divisions
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject as JsonObject
from agent_ops.jsontypes import is_list, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


from agent_ops.decision_review_receipt import qualify as qualify
from agent_ops.decision_review_receipt import qualify_refusal as qualify_refusal
from agent_ops.decision_review_receipt import review_receipt as review_receipt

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


def gate_disposition(value: object) -> str:
    """Return the gate disposition, sending unresolved legacy gates for review."""
    if not has_provenance(value) or value.get("basis") == "owner-choice":
        return ""
    if _missing_field(value, GATE_REVIEW_FIELDS):
        return "division-review"
    disposition = field(value, "disposition")
    return disposition if disposition in GATE_DISPOSITIONS else "division-review"


def gate_needs_lead(provenance: object) -> bool:
    return gate_disposition(provenance) in ("authorized-route", "division-review")


def qualification_refusal(provenance: JsonObject) -> str:
    from agent_ops.decision_qualification import qualification_refusal as validate

    return validate(provenance)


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
    if row.get("tabled") is not None:
        return "The question is tabled."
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


def presentation_refusal(
    row: JsonObject,
    ident: str,
    *,
    active: bool,
    duplicate_ids: Mapping[str, str] | None = None,
) -> str:
    from agent_ops.decision_duplicates import presentation_refusal as refusal

    return refusal(row, ident, active=active, duplicate_ids=duplicate_ids)


def dashboard_eligible(
    row: JsonObject, duplicate_ids: Mapping[str, str] | None = None
) -> bool:
    """Return whether a row is a qualified owner decision for dashboard action.

    Dashboard access deliberately ignores the presenter slot.  The same
    qualification, owner-tier, and duplicate checks still apply to every row.
    """
    from agent_ops.decision_duplicates import (
        dashboard_eligible as eligible_for_dashboard,
    )

    return eligible_for_dashboard(row, duplicate_ids)


def decision_duplicates(rows: Sequence[JsonObject]) -> dict[str, str]:
    """Expose native duplicate detection over an already-read decision snapshot."""
    from agent_ops.decision_duplicates import duplicates

    return duplicates(list(rows), eligible)


def add_qualification_class(row: JsonObject, provenance: JsonObject) -> None:
    """Add an owner class without invalidating unchanged attested choices."""
    from agent_ops import decision_choices

    kept, stale = decision_choices.current(row), decision_choices.stale(row)
    row["provenance"] = provenance
    if kept or stale:
        decision_choices.record(row, kept)


class DecisionSourceUnavailable(OSError):
    """The live decision source or a retained receipt cannot be read safely."""


class DecisionSourceCorrupt(DecisionSourceUnavailable):
    """An authoritative ledger contains malformed records."""


def strict_rows(path: Path) -> list[JsonObject]:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError) as exc:
        raise DecisionSourceUnavailable("The decision ledger is unavailable") from exc
    if path.suffix == ".json":
        try:
            raw = json.loads(content, object_pairs_hook=JsonObject)
        except json.JSONDecodeError as exc:
            raise DecisionSourceCorrupt("The decision ledger is corrupt") from exc
        if not is_list(raw) or not all(isinstance(row, JsonObject) for row in raw):
            raise DecisionSourceCorrupt("The decision ledger is corrupt")
        return [row for row in raw if isinstance(row, JsonObject)]
    rows: list[JsonObject] = []
    for line in content.splitlines():
        if not line.strip():
            continue
        if (row := loads_object(line)) is None:
            raise DecisionSourceCorrupt("The decision archive is corrupt")
        rows.append(row)
    return rows


def current_rows() -> list[JsonObject]:
    """Read the active decision ledger without accepting a corrupt empty result."""
    return strict_rows(path_for_decisions())
