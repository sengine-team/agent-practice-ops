"""Validate and bind Staff-attested dashboard choices to a decision revision."""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Sequence

Choice = tuple[str, str]
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}", re.ASCII)
_MAX_CHOICES = 20
_SOURCE_FIELDS = ("id", "source", "division", "repo", "title", "summary", "question")


def validate(values: Sequence[Choice]) -> str:
    if len(values) > _MAX_CHOICES:
        return f"Qualification accepts at most {_MAX_CHOICES} choices."
    for choice_id, label in values:
        if _ID.fullmatch(choice_id) is None:
            return "Each choice ID must be a bounded canonical identifier."
        if not label.strip() or len(label.encode("utf-8")) > 2048:
            return "Each choice label must be nonblank and at most 2048 UTF-8 bytes."
    return (
        ""
        if len({choice_id for choice_id, _ in values}) == len(values)
        else "Choice IDs must be unique."
    )


def _revision(row: JsonObject, choices: Sequence[Choice]) -> str:
    source = {name: row.get(name) for name in _SOURCE_FIELDS}
    source.update(provenance=row.get("provenance"), choices=choices)
    raw = json.dumps(source, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _stored(row: JsonObject) -> tuple[Choice, ...]:
    values = row.get("staff_choices")
    if not is_list(values):
        return ()
    selected = tuple(
        (choice_id, label)
        for item in values
        if isinstance(item, JsonObject)
        and isinstance(choice_id := item.get("id"), str)
        and isinstance(label := item.get("label"), str)
    )
    return selected if len(selected) == len(values) else ()


def current(row: JsonObject) -> tuple[Choice, ...]:
    """Return choices only while their Staff receipt binds this exact decision."""
    choices = _stored(row)
    if (
        not choices
        or validate(choices)
        or any(label != label.strip() for _, label in choices)
    ):
        return ()
    revision = _revision(row, choices)
    receipt = f"staff-qualification:{row.get('id')}:{revision}"
    return (
        choices
        if row.get("staff_choice_revision") == revision
        and row.get("staff_choice_receipt") == receipt
        else ()
    )


def stale(row: JsonObject) -> bool:
    """Whether a structured Staff choice record no longer binds this decision."""
    return row.get("staff_choices") is not None and not current(row)


def record(row: JsonObject, values: Sequence[Choice]) -> None:
    """Replace a prior choice set only while recording a fresh Staff qualification."""
    if not values:
        for key in ("staff_choices", "staff_choice_revision", "staff_choice_receipt"):
            _ = row.pop(key, None)
        return
    choices = tuple((choice_id, label.strip()) for choice_id, label in values)
    revision = _revision(row, choices)
    row.update(
        staff_choices=[
            JsonObject(id=choice_id, label=label) for choice_id, label in choices
        ],
        staff_choice_revision=revision,
        staff_choice_receipt=f"staff-qualification:{row.get('id')}:{revision}",
    )
