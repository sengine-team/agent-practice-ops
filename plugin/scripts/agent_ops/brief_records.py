"""Structured briefs and their on-disk representation."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from agent_ops.jsontypes import ledger_rows

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

from agent_ops.brief_codec import (
    INTEGRATION_BLOCKER_PREFIX as INTEGRATION_BLOCKER_PREFIX,
)
from agent_ops.brief_codec import PASS_RE as _PASS_RE
from agent_ops.brief_codec import SEVERITIES as SEVERITIES
from agent_ops.brief_codec import Brief as Brief
from agent_ops.brief_codec import BriefInput as BriefInput
from agent_ops.brief_codec import Severity as Severity
from agent_ops.brief_codec import brief_from_json as brief_from_json
from agent_ops.brief_codec import is_heartbeat_brief as is_heartbeat_brief
from agent_ops.brief_codec import parse_severity as parse_severity
from agent_ops.brief_codec import parse_severity_filter as parse_severity_filter
from agent_ops.brief_codec import stop_summary as stop_summary


def filter_briefs(
    items: list[Brief], status: str, severities: frozenset[str]
) -> list[Brief]:
    return [
        item
        for item in items
        if status in ("all", item.status)
        and (not severities or item.severity in severities)
    ]


def resolve_heartbeats(items: list[Brief], result: Brief) -> list[Brief]:
    return [
        replace(b, resolved=result.created)
        if b.run_id == result.run_id and not b.is_worker_result and b.resolved is None
        else b
        for b in items
    ]


def protected_ids(
    decisions: list[JsonObject], holds: list[JsonObject]
) -> frozenset[str]:
    """Identify decision-bound briefs and unreleased merge hold targets."""
    return frozenset(
        str(row.get("id", ""))
        for row in decisions
        if row.get("cleared") is None
        and any(row.get(k) for k in ("provenance", "active", "answer"))
    ).union(str(row["key"]) for row in holds if row.get("released") is None)


def decision_owned(rows: list[JsonObject], brief_id: str) -> bool:
    """Return True when ``brief_id`` has an open qualified/active decision row."""
    return brief_id in protected_ids(rows, [])


def checked_ledger(path: Path, identity: str = "id") -> list[JsonObject]:
    """Read all records or reject the ledger before mutation."""
    try:
        return ledger_rows(path.read_text(encoding="utf-8"), identity)
    except FileNotFoundError:
        return []


@dataclass(frozen=True)
class WorkEvidence:
    protected: frozenset[str]
    handoffs: frozenset[tuple[str, str]]
    incomplete: tuple[str, ...] = ()

    def classify(self, item: Brief) -> str:
        if item.id in self.protected:
            return "open"
        if item.resolved is not None:
            return "resolved"
        if item.severity != "info":
            return "open"
        return self._info_status(item)

    def _info_status(self, item: Brief) -> str:
        if item.handoff_id:
            owner = item.division, item.handoff_id
            return "linked" if not item.work and owner in self.handoffs else "review"
        if item.work == "action":
            return "open"
        if item.work == "history" and (item.run_id in self.protected or item.has_hold):
            return "review"
        return "history" if item.work == "history" else "review"


def receipt_commit(item: Brief) -> str:
    """Recognize one complete worker gate receipt, never a title alone."""
    if not item.run_id or item.entries or item.has_hold:
        return ""
    text = f"{item.title}\n{item.summary}"
    if not _PASS_RE.search(text) or re.search(
        r"\b(?:pending|failed?|failure|blocked|blocker|outstanding|follow[- ]?up|remaining|todo|required|deferred|needs?|unresolved|action|awaiting|must)\b|\?",
        text,
        re.IGNORECASE,
    ):
        return ""
    matches = re.findall(
        r"^commit:[ \t]*([a-f0-9]{40}|[a-f0-9]{64})[ \t]*$",
        item.summary,
        re.IGNORECASE | re.MULTILINE,
    )
    return matches[0] if len(matches) == 1 else ""


@dataclass
class Retention:
    protected: frozenset[str]
    linked: set[tuple[str, str]]
    allowed: frozenset[str] | None

    @classmethod
    def load(
        cls, root: Path, allowed: frozenset[str] | None, queues: list[Path]
    ) -> Retention:
        """Validate all related queues before any retained links can disappear."""
        holds = checked_ledger(root / "merge-holds.json", "key")
        protected = protected_ids(checked_ledger(root / "decisions.json"), holds)
        # Hold provenance must survive pruning without becoming open work.
        protected = protected.union(
            str(row.get("source", "cli"))
            for row in holds
            if row.get("released") is None
        )
        for path in queues:
            _ = checked_ledger(path)
        for path in (root / "briefs").glob("*.json"):
            if any(brief_from_json(row) is None for row in checked_ledger(path)):
                raise ValueError(f"Malformed brief in {path.name}")
        return cls(protected, set(), allowed)

    def retain(self, brief: Brief) -> bool:
        if brief.handoff_id and brief.resolved is None:
            self.linked.add((brief.division, brief.handoff_id))
        return not self.protected.isdisjoint((brief.id, brief.run_id))
