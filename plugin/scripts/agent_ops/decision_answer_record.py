"""Set the canonical owner answer fields shared by CLI and dashboard."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import authority, owner_direct
from agent_ops.decision_records import list_decisions

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops.jsontypes import JsonObject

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
