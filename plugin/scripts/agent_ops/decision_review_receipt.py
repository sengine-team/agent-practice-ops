"""Decision review receipt."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Literal

from agent_ops import briefs, commands, divisions, handoffs, wake
from agent_ops.decision_dialog import field
from agent_ops.jsontypes import JsonObject, is_list

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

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


def review_revisions(
    rows: list[JsonObject],
    *,
    previously_notified: bool = False,
    held: Collection[str] = (),
) -> dict[str, str]:
    """Fingerprint each open, unqualified brief the oversee desk should review."""
    from agent_ops import decision_briefs, sprawl_approvals

    candidates = [
        row
        for row in rows
        if decision_briefs.awaits_review(row)
        and field(row, "id") not in held
        and (
            not previously_notified
            or row.get("notified") == decision_briefs.review_key(row)
        )
    ]
    granted = sprawl_approvals.granted_decisions(
        {field(row, "id") for row in candidates}
    )
    keys = ("division", "repo", "title", "summary", "seen")
    return {
        bid: hashlib.sha256(
            json.dumps([row.get(key) for key in keys]).encode()
        ).hexdigest()
        for row in candidates
        if (bid := field(row, "id")) not in granted
    }


def escalate_authority_deferrals(rows: list[JsonObject], now: float) -> None:
    """Promote open briefs cited by ``defer authority <brief-id>`` to oversee."""
    from agent_ops.decision_answer_record import deferred_authority_brief_ids

    open_items = briefs.list_briefs()
    by_id = {b.id: b for b in open_items}
    by_row = {field(r, "id"): r for r in rows}
    cited = deferred_authority_brief_ids(f"{b.title}\n{b.summary}" for b in open_items)
    for bid in cited:
        target = by_id.get(bid)
        if target is None:
            continue
        row = by_row.get(bid)
        if row is None:
            row = JsonObject(
                id=target.id,
                source="brief",
                pane="",
                kind="question",
                division=target.division,
                repo=target.repo,
                title=target.title,
                summary=target.summary,
                seen=target.created,
            )
            rows.append(row)
            by_row[bid] = row
        if any(row.get(k) is not None for k in ("answer", *_SETTLED)):
            continue
        _ = row.pop("review_notified_at", None)
        row["review_notified"] = True
        receipt = f"h-authority-defer-{bid}"
        if (
            row.get("authority_escalated_receipt") == receipt
            or handoffs.find_handoff(receipt) is not None
        ):
            row["authority_escalated_receipt"] = receipt
            continue
        _ = handoffs.add_handoff(
            handoffs.HandoffInput(
                division=divisions.OVERSEE_DIVISION,
                title=f"Authority deferral: {target.title}",
                message=(
                    f"Division {target.division} deferred authority on {bid}: "
                    f"{target.summary or target.title}"
                ),
                repo=target.repo,
                priority="urgent",
            ),
            now=now,
            receipt=receipt,
        )
        row["authority_escalated_receipt"] = receipt
        _ = commands.make_runner("notify-send")(
            [
                "agent-ops",
                f"Authority deferral ({target.division}): {bid} — {target.title}",
            ]
        )
