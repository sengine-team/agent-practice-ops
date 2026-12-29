"""Record the verified qualification and its optional Staff choices."""

from __future__ import annotations

from argparse import SUPPRESS
from typing import TYPE_CHECKING

from agent_ops import (
    decision_authority,
    decision_briefs,
    decision_choices,
    decision_records,
    divisions,
)
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse

    from agent_ops import owner_direct


def record_qualification(
    key: str, provenance: JsonObject, choices: tuple[decision_choices.Choice, ...]
) -> str:
    if refusal := qualification_refusal(provenance) or decision_choices.validate(
        choices
    ):
        return refusal
    if choices and decision_records.gate_needs_lead(provenance):
        return "Staff choices require an owner-required qualification."
    path = decision_records.path_for_decisions()
    with divisions.file_lock(path):
        rows = divisions.read_json_list_strict(path)
        row = next((item for item in rows if item.get("id") == key), None)
        if row is None:
            row = decision_briefs.open_briefs().get(key)
            if row is None:
                return "The question no longer has a decision record."
            rows.append(row)
        refusal = _record(row, provenance, choices)
        if refusal is None:
            divisions.write_json_list(path, rows)
    return refusal or ""


def qualification_refusal(provenance: JsonObject) -> str:
    """Validate the native provenance required to qualify one owner question."""
    if provenance.get("basis") not in decision_records.PROVENANCE_BASES:
        return "Qualification requires a valid --basis."
    owner_choice = provenance.get("basis") == "owner-choice"
    required = decision_records.PROVENANCE_FIELDS + (
        () if owner_choice else decision_records.GATE_REVIEW_FIELDS
    )
    missing = next(
        (name for name in required if not field(provenance, name).strip()), ""
    )
    if missing:
        return f"Qualification requires a nonblank --{missing.replace('_', '-')}."
    if owner_choice and not provenance.keys().isdisjoint(
        (*decision_records.GATE_REVIEW_FIELDS, "disposition")
    ):
        return "--basis owner-choice cannot use approval gate fields."
    if (
        not owner_choice
        and provenance.get("disposition") not in decision_records.GATE_DISPOSITIONS
    ):
        return "Approval gate qualification requires a valid --disposition."
    return ""


def _record(
    row: JsonObject,
    provenance: JsonObject,
    choices: tuple[decision_choices.Choice, ...],
) -> str | None:
    if refusal := decision_records.question_refusal(
        row
    ) or decision_briefs.current_source_refusal(row):
        return refusal
    active = row.get("active") is True and decision_records.eligible(row)
    if active and not decision_records.gate_needs_lead(provenance):
        if _adds_class(row, provenance, choices):
            decision_records.add_qualification_class(row, provenance)
            return None
        if row.get("provenance") != provenance:
            return "The active question already has different provenance."
        if not choices and not decision_choices.stale(row):
            return ""
    row["provenance"] = provenance
    if choices or decision_choices.stale(row):
        decision_choices.record(row, choices)
    return None


_CLASS_FIELDS = frozenset({"class", "class_tier", "evidence_source"})


def _adds_class(
    row: JsonObject,
    provenance: JsonObject,
    choices: tuple[decision_choices.Choice, ...],
) -> bool:
    """Whether the call only adds a class to an unclassed active qualification."""
    old = row.get("provenance")
    if not isinstance(old, JsonObject) or "class" in old or "class" not in provenance:
        return False
    rest = {k: v for k, v in provenance.items() if k not in _CLASS_FIELDS}
    if choices and choices != decision_choices.current(row):
        return False
    return rest == old


_QUALIFICATION_MESSAGES = {
    "authorized-route": "Recorded an authorized route for {key}. The tick returns it to the owning lead.",
    "division-review": "Recorded {key} for continued review by the owning lead.",
}


def register(q: argparse.ArgumentParser) -> None:
    dr = decision_records
    _ = q.add_argument("id")
    _ = q.add_argument("--basis", required=True, choices=dr.PROVENANCE_BASES)
    _ = q.add_argument(
        "--choice",
        nargs=2,
        action="append",
        default=[],
        metavar=("ID", "LABEL"),
        help="Staff-attested owner choice. Repeat for each choice.",
    )
    for name in dr.PROVENANCE_FIELDS:
        _ = q.add_argument(f"--{name}", required=True)
    _ = q.add_argument("--disposition", choices=dr.GATE_DISPOSITIONS, default=SUPPRESS)
    _ = q.add_argument("--class", dest="class_id", default="", metavar="ID")
    decision_authority.add_evidence_source(q)
    gate_help = (
        "citation for the owning lead's review",
        "cited finding on existing authority",
        "cited finding on routes preserving required evidence",
    )
    for name, text in zip(dr.GATE_REVIEW_FIELDS, gate_help, strict=True):
        _ = q.add_argument(f"--{name.replace('_', '-')}", help=text, default=SUPPRESS)


def qualify_command(
    args: argparse.Namespace,
    decision_id: str,
    log: decision_authority.EventLog,
    direction: owner_direct.OwnerDirection | None = None,
) -> str:
    names = {
        "basis",
        *decision_records.PROVENANCE_FIELDS,
        *decision_records.GATE_REVIEW_FIELDS,
        "disposition",
    }
    provenance = JsonObject(
        (name, str(getattr(args, name)).strip())
        for name in sorted(names.intersection(vars(args)))
    )
    grant = decision_authority.classify(args, provenance)
    choices = tuple((str(choice_id), str(label)) for choice_id, label in args.choice)
    if refusal := decision_records.qualify_refusal(decision_id, provenance, choices):
        raise ValueError(refusal)
    return _QUALIFICATION_MESSAGES.get(
        decision_records.gate_disposition(provenance),
        "Qualified {key} for the owner queue.",
    ).format(key=args.id) + decision_authority.qualify_note(
        log, decision_id, grant, provenance, direction
    )
