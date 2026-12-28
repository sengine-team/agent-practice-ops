"""Pure signal, age, provenance, and owner-origin predicates for the dashboard."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal, TypeGuard

from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.brief_records import Brief
    from agent_ops.handoffs import Handoff

TierName = Literal[
    "owner-required",
    "oversee-qualification",
    "division-review",
    "unrouted/stale",
]

TIERS: tuple[tuple[TierName, str], ...] = (
    ("owner-required", "Owner Required"),
    ("oversee-qualification", "Oversee Qualification"),
    ("division-review", "Division Review"),
    ("unrouted/stale", "Unrouted / Stale"),
)

_PROVENANCE_BASES = frozenset(
    {"binding-rule", "reserved-action", "owner-record", "owner-choice"}
)
_PROVENANCE_FIELDS = ("expert", "source", "action", "consequence", "recommendation")
_GATE_REVIEW_FIELDS = ("lead_review", "authority", "equivalent_route")
_GATE_DISPOSITIONS = frozenset(
    {"authorized-route", "division-review", "owner-required"}
)
_HANDOFF_ID_RE = re.compile(r"\bh-\d{8}-\d{4}-[0-9a-f]+\b")
_OWNER_ORIGIN_RE = re.compile(
    r"\bowner[- ](?:initiated|request(?:ed)?|directive|direction|order|asked|rule)\b",
    re.IGNORECASE,
)


def text_field(row: Mapping[str, object], key: str) -> str:
    """Return a stripped string field from a JSON mapping, or empty string."""
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def num_field(row: Mapping[str, object], key: str) -> float | None:
    """Return a numeric timestamp from a JSON mapping, excluding booleans."""
    value = row.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def has_provenance(value: object) -> TypeGuard[JsonObject]:
    """Return True when ``value`` carries a complete decision provenance block."""
    return (
        isinstance(value, JsonObject)
        and value.get("basis") in _PROVENANCE_BASES
        and all(text_field(value, name) for name in _PROVENANCE_FIELDS)
    )


def gate_disposition(provenance: object) -> str:
    """Return the normalized gate disposition for a provenance block."""
    if not has_provenance(provenance) or provenance.get("basis") == "owner-choice":
        return ""
    if not all(text_field(provenance, name) for name in _GATE_REVIEW_FIELDS):
        return "division-review"
    disposition = text_field(provenance, "disposition")
    return disposition if disposition in _GATE_DISPOSITIONS else "division-review"


def has_receipt_prefix(row: Mapping[str, object], prefix: str) -> bool:
    """Return True when ``row`` carries a nonblank receipt key starting with ``prefix``."""
    return any(
        key.startswith(prefix)
        and key.endswith("_receipt")
        and bool(text_field(row, key))
        for key in row
    )


def is_reappeared_stale(row: Mapping[str, object]) -> bool:
    """Return True for an answered dialog that reappeared after acknowledgement."""
    if row.get("cleared") is not None or row.get("answer") is None:
        return False
    if has_receipt_prefix(row, "stale"):
        return True
    acknowledged = num_field(row, "acknowledged")
    reappeared = num_field(row, "reappeared")
    return (
        acknowledged is not None
        and reappeared is not None
        and reappeared >= acknowledged
    )


def is_waiting_row(row: Mapping[str, object]) -> bool:
    """Return True when a decision record is still waiting for action."""
    if is_reappeared_stale(row):
        return True
    settled = ("cleared", "local_disposition", "answer", "tabled")
    return all(row.get(key) is None for key in settled)


def _is_owner_handoff(handoff: Handoff) -> bool:
    lower_title = handoff.title.lower()
    if lower_title.startswith("owner answer"):
        return False
    return lower_title.startswith("owner:") or bool(
        _OWNER_ORIGIN_RE.search(f"{handoff.title}\n{handoff.message}")
    )


def is_owner_initiated(
    row: Mapping[str, object],
    brief: Brief | None,
    handoff_index: Mapping[str, Handoff],
) -> bool:
    """Return True when a decision originates from an owner request or directive."""
    if row.get("owner_initiated") is True:
        return True
    provenance = row.get("provenance")
    prov_source = (
        text_field(provenance, "source") if isinstance(provenance, JsonObject) else ""
    )
    title, summary = (
        (brief.title, brief.summary)
        if brief is not None
        else (text_field(row, "title"), text_field(row, "summary"))
    )
    combined = f"{title}\n{summary}"
    return bool(_OWNER_ORIGIN_RE.search(combined)) or any(
        (matched := handoff_index.get(ref)) is not None and _is_owner_handoff(matched)
        for ref in _HANDOFF_ID_RE.findall(f"{prov_source}\n{combined}")
    )


def created_timestamp(row: Mapping[str, object], brief: Brief | None) -> float:
    """Return the earliest known creation timestamp for age calculation."""
    if brief is not None and brief.created > 0:
        return brief.created
    stamps = [
        stamp
        for key in ("created", "seen", "reappeared")
        if (stamp := num_field(row, key)) is not None and stamp > 0
    ]
    return min(stamps, default=0.0)


def owner_priority(
    row: Mapping[str, object],
    brief: Brief | None,
    handoff_index: Mapping[str, Handoff],
) -> str:
    if is_owner_initiated(row, brief, handoff_index):
        return "Owner requested"
    if gate_disposition(row.get("provenance")) == "owner-required":
        return "Owner approval"
    return "Owner choice"
