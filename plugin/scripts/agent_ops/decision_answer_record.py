"""Set the canonical owner answer fields shared by CLI and dashboard."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import authority

if TYPE_CHECKING:
    from agent_ops.jsontypes import JsonObject


def record_answer(
    row: JsonObject, answer: str, now: float, *, evidence: str = "", knowledge: str = ""
) -> None:
    row.update(
        answer=answer,
        answered=now,
        ruling_evidence=evidence,
        division_knowledge=knowledge,
        approval=authority.owner_receipt(row.get("provenance"), evidence, now),
    )
