"""Division plan contract."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.verification_markdown import (
    contract_lines,
    contract_section,
    unit_dependencies,
)
from agent_ops.verification_receipt import last_verdicts, rows_of

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import TextIO

    from agent_ops.jsontypes import JsonObject


SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_OPEN_STATUSES = frozenset({"active", "approved"})

_STATUS = re.compile(r"^status:\s*[\"']?([\w-]+)", re.MULTILINE)


def plan_is_open(text: str) -> bool:
    """Return whether frontmatter marks the plan active or approved."""
    if not text.startswith("---\n"):
        return False
    end = text.find("\n---", 4)
    match = _STATUS.search(text, 4, max(end, 0))
    return match is not None and match[1].lower() in _OPEN_STATUSES


@dataclass(frozen=True)
class Plan:
    dependencies: Mapping[str, frozenset[str]]
    shipped: frozenset[str] = frozenset()
    linked: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Contract:
    dependencies: Mapping[str, frozenset[str]]
    digest: str


def _linked_units(receipts: Sequence[dict[str, object]]) -> frozenset[str]:
    return frozenset(
        unit
        for receipt in receipts
        for row in rows_of(receipt.get("units"))
        if isinstance(unit := row.get("id"), str)
        and any(link.get("resolved") for link in rows_of(row.get("links")))
    )


def _stream_contract(stream: TextIO) -> tuple[str | None, list[str]]:
    """Read frontmatter and contract sections without buffering the entire plan."""
    if stream.readline() != "---\n":
        raise ValueError("missing frontmatter")
    status = None
    for line in stream:
        if line.startswith("---"):
            if status is None or status[1].lower() not in _OPEN_STATUSES:
                raise ValueError("inactive plan")
            return contract_lines(line.rstrip("\r\n") for line in stream)
        if status is None:
            status = _STATUS.match(line)
    raise ValueError("unterminated frontmatter")


def parse_contract(text: str | TextIO) -> Contract:
    """Extract the reusable contract portion of one open plan blob."""
    if isinstance(text, str) and not plan_is_open(text):
        return Contract({}, "")
    try:
        block, rows = (
            contract_section(text) if isinstance(text, str) else _stream_contract(text)
        )
        return Contract(
            unit_dependencies(rows),
            hashlib.sha256(block.encode()).hexdigest() if block is not None else "",
        )
    except ValueError:
        return Contract({}, "")


def plan_units(
    contract: Contract,
    receipts: Sequence[JsonObject],
    on_head: frozenset[str],
) -> Plan:
    eligible = [
        dict(receipt)
        for receipt in receipts
        if (not contract.digest or receipt.get("contract_sha256") == contract.digest)
        and isinstance(sha := receipt.get("commit"), str)
        and SHA.fullmatch(sha)
        and sha in on_head
    ]
    shipped = frozenset(
        unit
        for unit, verdict in last_verdicts(eligible).items()
        if verdict == "shipped"
    )
    return Plan(contract.dependencies, shipped, _linked_units(eligible))
