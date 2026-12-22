"""Determinism guards: owner questions and ready-work acknowledgments need evidence.

Callers use this module only. The rules live in ``guards_question`` and
``guards_ready_ack``; modes, events and garden counts in ``guards_base``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops.guards_evidence import NO_EVIDENCE as NO_EVIDENCE
from agent_ops.guards_evidence import AckEvidence as AckEvidence
from agent_ops.guards_evidence import evidence_from as evidence_from
from agent_ops.guards_question import UNCOVERED_HOSTS as UNCOVERED_HOSTS
from agent_ops.guards_question import owner_question as owner_question
from agent_ops.guards_question import owner_question_reason as owner_question_reason
from agent_ops.guards_ready_ack import guard_ack_id as guard_ack_id
from agent_ops.guards_ready_ack import ready_ack_refusal as ready_ack_refusal
from agent_ops.guards_ready_ack import split_ready as split_ready

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops.jsontypes import JsonObject


def garden_lines(events: Iterable[JsonObject], cutoff: float) -> list[str]:
    """Guard garden lines, noting the hosts the owner-question guard lacks."""
    from agent_ops import guards_base

    return guards_base.garden_lines(events, cutoff, UNCOVERED_HOSTS)
