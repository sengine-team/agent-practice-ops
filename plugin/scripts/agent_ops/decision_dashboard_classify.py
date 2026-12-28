"""Tier classification and item normalization for the waiting-decisions dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.decision_dashboard_render import format_age
from agent_ops.decision_dashboard_signals import (
    TIERS,
    TierName,
    created_timestamp,
    gate_disposition,
    has_provenance,
    has_receipt_prefix,
    is_owner_initiated,
    is_reappeared_stale,
    owner_priority,
    text_field,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.brief_records import Brief
    from agent_ops.handoffs import Handoff
    from agent_ops.jsontypes import JsonObject

__all__ = [
    "TIERS",
    "DashboardItem",
    "TierName",
    "item_from_row",
    "item_from_unobserved_brief",
]

_ROUTING_RECEIPTS = (
    "review_receipt",
    "route_receipt",
    "review-gate_receipt",
    "review-authorized-route_receipt",
)


@dataclass(frozen=True)
class DashboardItem:
    """One waiting decision normalized for grouped dashboard rendering."""

    id: str
    tier: TierName
    source: str
    kind: str
    division: str
    repo: str
    title: str
    age_seconds: int
    age: str
    created_at: float
    owner_initiated: bool
    priority: str
    active: bool
    stale: bool
    reason: str
    next_action: str


def _classify_qualified(
    row: Mapping[str, object], div: str, age_seconds: int, stale_after: float
) -> tuple[TierName, bool, str, str]:
    did = text_field(row, "id") or "?"
    disposition = gate_disposition(row.get("provenance"))
    is_stale = age_seconds >= stale_after
    if disposition in ("", "owner-required"):
        active = row.get("active") is True
        reason = "active owner question" if active else "qualified for owner queue"
        action = (
            f'Ask owner (`agent-ops decisions next`) and run `agent-ops decisions answer {did} "<reply>"`'
            if active
            else f'Wait for promotion or answer with `agent-ops decisions answer {did} "<reply>" --evidence <ref>`'
        )
        return ("owner-required", is_stale, reason, action)
    prefix = (
        "review-authorized-route-recovery-"
        if disposition == "authorized-route"
        else "review-gate-recovery-"
    )
    recovery = has_receipt_prefix(row, prefix)
    if recovery or is_stale:
        reason = "recovery escalated" if recovery else "stale division review"
        return (
            "unrouted/stale",
            True,
            reason,
            f"Lead ({div}) inspect review/recovery handoff for `{did}` and resolve or update evidence",
        )
    return (
        "division-review",
        False,
        f"returned to lead ({disposition})",
        f"Lead ({div}) apply {disposition} for `{did}` via `agent-ops decisions local` or send gate evidence",
    )


def _classify_brief(
    did: str, age_seconds: int, stale_after: float
) -> tuple[TierName, bool, str, str]:
    if age_seconds >= stale_after:
        return (
            "unrouted/stale",
            True,
            "stale unqualified brief",
            f"Triage `{did}`: qualify (`agent-ops decisions qualify {did}`) or close (`agent-ops decisions close {did}`)",
        )
    return (
        "oversee-qualification",
        False,
        "awaiting oversee qualification",
        f"General Staff verify `{did}` and run `agent-ops decisions qualify {did}` (or `close` if lead-scoped)",
    )


def _classify_dialog(
    row: Mapping[str, object], div: str, age_seconds: int, stale_after: float
) -> tuple[TierName, bool, str, str]:
    did = text_field(row, "id") or "?"
    kind = text_field(row, "kind") or "unknown"
    is_stale = age_seconds >= stale_after
    if not any(text_field(row, key) for key in _ROUTING_RECEIPTS):
        return (
            "unrouted/stale",
            is_stale,
            "unrouted Herdr dialog",
            f"Run `agent-ops decisions tick` to route dialog `{did}` to `{div}`",
        )
    prefix = "review-recovery-" if kind == "question" else "recovery-"
    recovery = has_receipt_prefix(row, prefix)
    if recovery or is_stale:
        reason = "recovery escalated" if recovery else "stale Herdr dialog"
        return (
            "unrouted/stale",
            True,
            reason,
            f"Inspect `{div}` recovery handoff and verify Herdr dialog `{did}`",
        )
    return (
        "division-review",
        False,
        f"routed Herdr {kind} dialog",
        f"Lead ({div}) inspect Herdr dialog `{did}` and handle or escalate to oversee",
    )


def _classify_row(
    row: Mapping[str, object],
    open_briefs: Mapping[str, Brief],
    div: str,
    timing: tuple[int, float],
) -> tuple[TierName, bool, str, str]:
    age_seconds, stale_after = timing
    did = text_field(row, "id") or "?"
    if is_reappeared_stale(row):
        return (
            "unrouted/stale",
            True,
            "reappeared after answer",
            f"Verify dialog revision and clear stale dialog `{did}`",
        )
    is_brief = row.get("source") == "brief"
    if is_brief and did not in open_briefs:
        return (
            "unrouted/stale",
            True,
            "source brief no longer open",
            f"Run `agent-ops decisions tick` to clear orphaned brief `{did}`",
        )
    if row.get("kind") == "question" and has_provenance(row.get("provenance")):
        return _classify_qualified(row, div, age_seconds, stale_after)
    return (
        _classify_brief(did, age_seconds, stale_after)
        if is_brief
        else _classify_dialog(row, div, age_seconds, stale_after)
    )


def _row_title(row: Mapping[str, object], brief: Brief | None) -> str:
    if brief is not None and brief.title:
        return brief.title
    candidates = (
        text_field(row, k) for k in ("title", "question", "pane", "agent", "kind")
    )
    return next((c for c in candidates if c), "decision")


def _row_division_and_repo(
    row: Mapping[str, object], brief: Brief | None
) -> tuple[str, str]:
    brief_div = brief.division if brief is not None else ""
    brief_repo = brief.repo if brief is not None else ""
    return brief_div or text_field(
        row, "division"
    ) or "general", brief_repo or text_field(row, "repo")


def item_from_row(
    row: JsonObject,
    open_briefs: Mapping[str, Brief],
    handoff_index: Mapping[str, Handoff],
    timing: tuple[float, float],
) -> DashboardItem:
    """Normalize a waiting decision record into a ``DashboardItem``."""
    now, stale_after = timing
    did = text_field(row, "id") or "?"
    brief = open_briefs.get(did)
    created = created_timestamp(row, brief)
    age_seconds = max(0, int(now - created)) if created > 0 else 0
    division, repo = _row_division_and_repo(row, brief)
    tier, stale, reason, next_action = _classify_row(
        row, open_briefs, division, (age_seconds, stale_after)
    )
    priority = owner_priority(row, brief, handoff_index)
    return DashboardItem(
        id=did,
        tier=tier,
        source="brief" if row.get("source") == "brief" else "dialog",
        kind=text_field(row, "kind") or "unknown",
        division=division,
        repo=repo,
        title=_row_title(row, brief),
        age_seconds=age_seconds,
        age=format_age(age_seconds),
        created_at=created,
        owner_initiated=is_owner_initiated(row, brief, handoff_index),
        priority=priority,
        active=row.get("active") is True and tier == "owner-required",
        stale=stale,
        reason=reason,
        next_action=next_action,
    )


def item_from_unobserved_brief(
    brief: Brief,
    handoff_index: Mapping[str, Handoff],
    timing: tuple[float, float],
) -> DashboardItem:
    """Normalize an open decision brief not yet tracked in ``decisions.json``."""
    now, stale_after = timing
    age_seconds = max(0, int(now - brief.created)) if brief.created > 0 else 0
    division = brief.division or "general"
    return DashboardItem(
        id=brief.id,
        tier="unrouted/stale",
        source="brief",
        kind="question",
        division=division,
        repo=brief.repo,
        title=brief.title,
        age_seconds=age_seconds,
        age=format_age(age_seconds),
        created_at=brief.created,
        owner_initiated=is_owner_initiated({}, brief, handoff_index),
        priority="Owner requested"
        if is_owner_initiated({}, brief, handoff_index)
        else "Owner choice",
        active=False,
        stale=age_seconds >= stale_after,
        reason="unobserved decision brief",
        next_action=f"Run `agent-ops decisions tick` to ingest `{brief.id}` (or review/close in `{division}`)",
    )
