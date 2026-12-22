"""Read and merge the per-rule, per-division Sprawl intake records."""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import handoffs

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.garden_sprawl import Priority, RefactorHandoff

_RANK: dict[str, int] = {"low": 0, "normal": 1, "high": 2}
_LINE = re.compile(r"^- \[(low|normal|high)\] (.+?) \| ")


class Group(NamedTuple):
    division: str
    rule: str


class Record(NamedTuple):
    """One generation of a group's record, as currently stored."""

    ident: str
    lines: dict[str, str]
    item: handoffs.Handoff | None


def _lines(message: str) -> dict[str, str]:
    found = ((_LINE.match(line), line) for line in message.splitlines())
    return {match[2]: line for match, line in found if match}


def read_records(group: Group) -> list[Record]:
    """Every generation, ending with the one that may still take repositories.

    A delivered or linked record has been seen, so it gains no repository.
    """
    found: list[Record] = []
    for generation in itertools.count():
        key = json.dumps((group.rule, group.division, generation)).encode()
        ident = f"garden-sprawl-{hashlib.sha256(key).hexdigest()}"
        item = handoffs.find_receipt(group.division, ident)
        found.append(Record(ident, _lines(item.message) if item else {}, item))
        if item is None or not (item.done or item.delivered or item.runs):
            return found
    raise AssertionError("unreachable")


def refreshed(
    record: Record,
    rule: str,
    debts: Sequence[tuple[RefactorHandoff, str]],
    elsewhere: frozenset[str] | None,
) -> dict[str, str]:
    """``record``'s lines after this scan.

    It gains repositories only when ``elsewhere`` names those other records hold.
    """
    lines = dict(record.lines)
    for debt, old in debts:
        repo = str(debt.checkout)
        if rule == "redesign-due" and not debt.redesign_known:
            continue
        found = next((item for item in debt.rules if item.rule == rule), None)
        if found is None:
            _ = lines.pop(repo, None)
        elif repo in lines or (elsewhere is not None and repo not in elsewhere):
            text = " ".join(found.text.split())
            replaces = f" Replaces {old}." if old else ""
            lines[repo] = f"- [{found.priority}] {repo} | {text}{replaces}"
    return lines


def priority_of(lines: Sequence[str]) -> Priority:
    ranks = (_RANK[match[1]] for line in lines if (match := _LINE.match(line)))
    best = max(ranks, default=0)
    return "high" if best == _RANK["high"] else "normal" if best else "low"
