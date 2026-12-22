"""Keep concurrent copies of an identical qualified brief out of the owner slot."""

from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections import defaultdict
from typing import TYPE_CHECKING

from agent_ops.decision_dialog import field

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.jsontypes import JsonObject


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
