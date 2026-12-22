"""Decision review receipt."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from agent_ops import divisions, handoffs, wake
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Iterable

_NOTICE_RECEIPTS = (
    "route_receipt",
    "review_receipt",
    "review-gate_receipt",
    "review-authorized-route_receipt",
)
_SETTLED = ("cleared", "local_disposition", "tabled")


def qualify(
    key: str, provenance: JsonObject, choices: tuple[tuple[str, str], ...] = ()
) -> bool:
    """Record the desk's disposition if the decision and provenance qualify."""
    return not qualify_refusal(key, provenance, choices)


def qualify_refusal(
    key: str, provenance: JsonObject, choices: tuple[tuple[str, str], ...] = ()
) -> str:
    """Record a qualification and report any refusal."""
    from agent_ops.decision_qualification import record_qualification

    return record_qualification(key, provenance, choices)


def review_receipt(
    watermark: JsonObject, notices: list[handoffs.Handoff]
) -> handoffs.Handoff | None:
    key = field(watermark, "key")
    if not is_list(watermark.get("pending")):
        _ = watermark.pop("covered", None)
        _ = watermark.pop("key", None)
    elif key:
        receipt = wake.receipt_id(
            divisions.OVERSEE_DIVISION, "", f"decisions-scan:{key}"
        )
        active = next((item for item in notices if item.id == receipt), None)
        if active is not None or is_list(watermark.get("covered")):
            return active
        prior = handoffs.find_handoff(receipt)
        if prior is not None and prior.delivered is not None and prior.done is None:
            return None
    return notices[-1]


def owner_tier(cls: object) -> str:
    """Empty when ``cls`` names an owner-tier class, else why not."""
    from agent_ops import authority

    table = authority.load_table()
    grant = table.get(cls) if isinstance(cls, str) else None
    if grant is None:
        return f"provenance class {cls!r} is not in approval-authority.toml"
    if grant.tier != "owner":
        return (
            f"class {grant.id} is {grant.tier} tier; the lead decides it, not the owner"
        )
    return ""


def notice_row(rows: Iterable[JsonObject], receipt: str) -> JsonObject | None:
    """The decision whose inspection, answer or review route has ``receipt``."""
    return next(
        (r for r in rows if any(field(r, key) == receipt for key in _NOTICE_RECEIPTS)),
        None,
    )


def recorded_state(
    row: JsonObject, item: handoffs.Handoff
) -> Literal["current", "stale"] | None:
    """Judge a notice from its record alone, or None when its dialog must be read.

    An owner answer stays deliverable after its source dialog closes.
    """
    if item.decision_notice == "owner-answer" or row.get("source") == "brief":
        return "current"
    if field(row, "answer"):
        routed = field(row, "route_receipt") == item.id
        return "current" if item.decision_notice is None and routed else "stale"
    return "stale" if any(row.get(key) is not None for key in _SETTLED) else None
