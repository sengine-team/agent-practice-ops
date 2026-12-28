"""Keep concurrent copies of an identical qualified brief out of the owner slot."""

from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections import defaultdict
from typing import TYPE_CHECKING

from agent_ops.decision_dialog import field

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops.jsontypes import JsonObject


_QUALIFY = (
    "agent-ops decisions qualify {id} --basis reserved-action "
    "--disposition owner-required --class <owner-tier class> ..."
)


def _identity(row: JsonObject) -> str:
    # Never infer scope from a dialog transcript or a bare title.
    if row.get("source") != "brief" or row.get("kind") != "question":
        return ""
    if not all(field(row, k).strip() for k in ("id", "division", "title", "summary")):
        return ""
    keys = (
        "division",
        "repo",
        "title",
        "summary",
        "question",
        "provenance",
        "staff_choices",
    )
    return json.dumps([row.get(k) for k in keys], sort_keys=True)


def _answers(group: list[JsonObject]) -> list[tuple[int | float, str]]:
    # A later ledger row can win only if its timestamp exceeds all earlier answers.
    answers: list[tuple[int | float, str]] = []
    for row in group:
        at = row.get("answered")
        if not isinstance(at, (int, float)) or not field(row, "answer").strip():
            continue
        if isinstance(at, float) and math.isnan(at):
            continue
        if not answers or at > answers[-1][0]:
            answers.append((at, field(row, "id")))
    return answers


def _answered_since(answers: list[tuple[int | float, str]], seen: object) -> str:
    # A new request after an answer may need fresh approval.
    if not isinstance(seen, (int, float)):
        return ""
    index = bisect_left(answers, seen, key=lambda answer: answer[0])
    if index < len(answers) and answers[index][0] >= seen:
        return answers[index][1]
    return ""


def _group_copies(
    group: list[JsonObject], eligible: Callable[[JsonObject], bool]
) -> dict[str, str]:
    answers = _answers(group)
    pending = [r for r in group if eligible(r)]
    result: dict[str, str] = {}
    primary = ""
    for row in sorted(pending, key=lambda r: r.get("active") is not True):
        key = field(row, "id")
        original = _answered_since(answers, row.get("seen")) or primary
        if not original:
            primary = key
        elif original != key:
            result[key] = original
    return result


def duplicates(
    rows: list[JsonObject], eligible: Callable[[JsonObject], bool]
) -> dict[str, str]:
    """Return duplicate ID to original ID without copying any disposition."""

    groups: defaultdict[str, list[JsonObject]] = defaultdict(list)
    for row in rows:
        if row.get("provenance") is None or (
            row.get("cleared") is not None and not row.get("answer")
        ):
            continue
        if key := _identity(row):
            groups[key].append(row)
    result: dict[str, str] = {}
    for group in groups.values():
        if len(group) > 1:
            result.update(_group_copies(group, eligible))
    return result


def presentation_refusal(
    row: JsonObject,
    ident: str,
    *,
    active: bool,
    duplicate_ids: Mapping[str, str] | None = None,
) -> str:
    """Return why one record cannot accept an owner-facing presentation."""
    from agent_ops import decision_records as records
    from agent_ops.decision_review_receipt import owner_tier

    if not records.open_question(row) or not records.eligible(row):
        why = records.question_refusal(row) or records.answer_gate_refusal(
            row.get("provenance")
        )
        return f"decision {ident} is not an open owner question: {why}"
    provenance = row.get("provenance")
    if not records.has_provenance(provenance):
        return f"decision {ident} is not qualified; run `{_QUALIFY.format(id=ident)}`"
    owner = provenance.get("disposition") == "owner-required"
    if not (owner or provenance.get("basis") == "owner-choice"):
        return (
            f"decision {ident} is not owner-required; run "
            f"`{_QUALIFY.format(id=ident)}` if an owner-tier class covers it"
        )
    if active and row.get("active") is not True:
        return "decision is not in the active slot"
    refusal = owner_tier(provenance.get("class"))
    if not refusal and row.get("source") == "brief":
        copies = (
            duplicate_ids
            if duplicate_ids is not None
            else duplicates(
                records.list_decisions(),
                records.eligible,
            )
        )
        if original := copies.get(ident):
            refusal = f"decision {ident} duplicates {original}. Review with agent-ops decisions reconcile"
    return refusal


def dashboard_eligible(
    row: JsonObject, duplicate_ids: Mapping[str, str] | None = None
) -> bool:
    """Return whether a row qualifies for owner dashboard action."""
    ident = field(row, "id")
    return bool(ident) and not presentation_refusal(
        row, ident, active=False, duplicate_ids=duplicate_ids
    )
