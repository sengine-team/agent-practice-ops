"""Validate decision provenance and approval gate dispositions."""

from __future__ import annotations

from typing import TypeGuard

from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

PROVENANCE_FIELDS = ("expert", "source", "action", "consequence", "recommendation")
PROVENANCE_BASES = ("binding-rule", "reserved-action", "owner-record", "owner-choice")
GATE_REVIEW_FIELDS = ("lead_review", "authority", "equivalent_route")
GATE_DISPOSITIONS = ("authorized-route", "division-review", "owner-required")


class DecisionRefusal(ValueError):
    """A decision mutation failed an admission check."""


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


def check_qualification(provenance: JsonObject) -> None:
    if provenance.get("basis") not in PROVENANCE_BASES:
        msg = "Qualification requires a valid --basis."
        raise DecisionRefusal(msg)
    owner_choice = provenance.get("basis") == "owner-choice"
    required = (
        PROVENANCE_FIELDS if owner_choice else (*PROVENANCE_FIELDS, *GATE_REVIEW_FIELDS)
    )
    for name in required:
        if not field(provenance, name).strip():
            msg = f"Qualification requires a nonblank --{name.replace('_', '-')}."
            raise DecisionRefusal(msg)
    if owner_choice:
        for name in (*GATE_REVIEW_FIELDS, "disposition"):
            if name in provenance:
                msg = f"--basis owner-choice cannot use --{name.replace('_', '-')}."
                raise DecisionRefusal(msg)
    elif provenance.get("disposition") not in GATE_DISPOSITIONS:
        msg = "Approval gate qualification requires a valid --disposition."
        raise DecisionRefusal(msg)
