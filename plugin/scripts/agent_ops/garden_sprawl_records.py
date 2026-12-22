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


class Records(NamedTuple):
    """One group's history: the record to write and the repositories closed out."""

    ident: str
    stored: dict[str, str]
    finished: frozenset[str]


def _lines(message: str) -> dict[str, str]:
    found = ((_LINE.match(line), line) for line in message.splitlines())
    return {match[2]: line for match, line in found if match}


def read_records(group: Group) -> Records:
    """Walk finished generations up to the open or not yet filed record."""
    finished: set[str] = set()
    for generation in itertools.count():
        key = json.dumps((group.rule, group.division, generation)).encode()
        ident = f"garden-sprawl-{hashlib.sha256(key).hexdigest()}"
        item = handoffs.find_receipt(group.division, ident)
        if item is None or item.done is None:
            stored = {} if item is None else _lines(item.message)
            return Records(ident, stored, frozenset(finished))
        finished.update(_lines(item.message))
    raise AssertionError("unreachable")


def merged(
    records: Records, rule: str, debts: Sequence[tuple[RefactorHandoff, str]]
) -> dict[str, str]:
    lines = dict(records.stored)
    for debt, old in debts:
        repo = str(debt.checkout)
        if rule != "redesign-due" or debt.redesign_known:
            _ = lines.pop(repo, None)
        for found in debt.rules:
            if found.rule == rule and repo not in records.finished:
                text = " ".join(found.text.split())
                replaces = f" Replaces {old}." if old else ""
                lines[repo] = f"- [{found.priority}] {repo} | {text}{replaces}"
    return lines


def priority_of(lines: Sequence[str]) -> Priority:
    ranks = (_RANK[match[1]] for line in lines if (match := _LINE.match(line)))
    best = max(ranks, default=0)
    return "high" if best == _RANK["high"] else "normal" if best else "low"
