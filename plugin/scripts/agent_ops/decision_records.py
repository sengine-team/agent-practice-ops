"""Read and update durable decision records and their gate provenance."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from agent_ops import divisions
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject as JsonObject

if TYPE_CHECKING:
    from pathlib import Path


from agent_ops.decision_review_receipt import owner_tier as _owner_tier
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
    if provenance.get("basis") not in PROVENANCE_BASES:
        return "Qualification requires a valid --basis."
    owner_choice = provenance.get("basis") == "owner-choice"
    required = PROVENANCE_FIELDS + (() if owner_choice else GATE_REVIEW_FIELDS)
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


_QUALIFY = (
    "agent-ops decisions qualify {id} --basis reserved-action "
    "--disposition owner-required --class <owner-tier class> ..."
)


def presentation_refusal(row: JsonObject, ident: str, *, active: bool) -> str:
    if not open_question(row) or not eligible(row):
        why = question_refusal(row) or (answer_gate_refusal(row.get("provenance")))
        return f"decision {ident} is not an open owner question: {why}"
    prov = row.get("provenance")
    if not has_provenance(prov):
        return f"decision {ident} is not qualified; run `{_QUALIFY.format(id=ident)}`"
    owner = prov.get("disposition") == "owner-required"
    if not (owner or prov.get("basis") == "owner-choice"):
        return (
            f"decision {ident} is not owner-required; run "
            f"`{_QUALIFY.format(id=ident)}` if an owner-tier class covers it"
        )
    if active and row.get("active") is not True:
        return "decision is not in the active slot"
    if refusal := _owner_tier(prov.get("class")):
        return refusal
    return _duplicate_refusal(row, ident)


def _duplicate_refusal(row: JsonObject, ident: str) -> str:
    from agent_ops.decision_duplicates import duplicates

    if row.get("source") == "brief" and (
        original := duplicates(list_decisions(), eligible).get(ident)
    ):
        return f"decision {ident} duplicates {original}. Review with agent-ops decisions reconcile"
    return ""
