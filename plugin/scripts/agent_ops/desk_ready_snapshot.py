"""Desk ready snapshot."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from agent_ops.jsontypes import is_list, loads_object

if TYPE_CHECKING:
    from agent_ops import (
        review_backpressure,
    )

READY_WORK_MARK = "Agent Ops ready-work check"

CHECK_PREFIX = f"{READY_WORK_MARK} ["

_ITEM_IDS_MARK = "\nReady item IDs: "


def item_id(item: str) -> str:
    if item.startswith(("handoff ", "blocker ", "brief ")):
        return item.partition(": ")[0]
    return item


def exact_snapshot(message: str, division: str) -> tuple[str, frozenset[str]] | None:
    """Accept a complete machine-readable snapshot with one matching check key."""
    body, mark, payload = message.partition(_ITEM_IDS_MARK)
    prefix = re.match(
        r"Agent Ops ready-work check \[([0-9a-f]{12})\] for division `([^`]+)`: ", body
    )
    if not mark or not prefix or prefix[2] != division:
        return None
    key = f"ready-work:{division}:{prefix[1]}"
    if re.findall(r"`(ready-work:[^`\s]+)`", body) != [key]:
        return None
    data = loads_object(payload)
    ids = data.get("items") if data else None
    if not is_list(ids) or not ids:
        return None
    hidden = re.search(r"; \+([0-9]+) more\. Review open handoffs,", body)
    if hidden and hidden[1] != str(len(ids) - 5):
        return None
    items = frozenset(i for i in ids if isinstance(i, str) and i.strip() == i and i)
    return (key, items) if len(items) == len(ids) else None


def snapshot_items(message: str) -> set[str]:
    body, mark, payload = message.partition(_ITEM_IDS_MARK)
    if mark:
        data = loads_object(payload)
        ids = data.get("items") if data is not None else None
        return (
            {item for item in ids if isinstance(item, str)} if is_list(ids) else set()
        )
    # Older notices retained only the displayed items.
    _, _, shown = body.partition("`: ")
    shown, _, _ = shown.partition(". Review open handoffs,")
    if re.search(r"(?:^|; )\+\d+ more(?:$|[. ])", shown):
        return set()
    return {item_id(item) for item in shown.split("; ")} - {""}


def checked_items(message: str, division: str) -> frozenset[str]:
    """Only complete notices for this desk can suppress or acknowledge work."""
    if _ITEM_IDS_MARK in message:
        exact = exact_snapshot(message, division)
        return exact[1] if exact else frozenset()
    prefix = re.match(
        r"Agent Ops ready-work check \[([0-9a-f]{12})\] for division `([^`]+)`: ",
        message,
    )
    if not prefix or prefix[2] != division or "Ready item IDs:" in message:
        return frozenset()
    keys = re.findall(r"`(ready-work:[^`\s]+)`", message)
    if keys and keys != [f"ready-work:{division}:{prefix[1]}"]:
        return frozenset()
    return frozenset(snapshot_items(message))


def format_wake_body(
    div_name: str,
    fp: str,
    items: tuple[str, ...],
    review: review_backpressure.BackpressureVerdict | None = None,
) -> str:
    extra = f"; +{len(items) - 5} more" if len(items) > 5 else ""
    shown = "; ".join(items[:5]) + extra
    advice = ""
    if review:
        counts = review.counts
        advice = f"Review load includes {counts.done_unmerged} finished unmerged, {counts.in_flight} in flight and {counts.open_review_briefs} review briefs. Limit {review.limit or 'off'}. "
        if not review.admitted:
            advice += "Clear pending reviews before submitting more builds. Keep unrelated reviews moving. "
        elif counts.done_unmerged:
            advice += "Resolve completed reviews alongside independent builds. "
    ready = [item.split(": ", 1)[0] for item in items if item.startswith("handoff ")]
    if len(ready) > 1 and (not review or review.admitted):
        advice += f"Check {', '.join(ready[:5])} for mutual dependencies and overlapping files. Submit the authorized independent subset together. Give each build exact --write-path entries. Keep queue IDs separate from launches. "

    return (
        f"{CHECK_PREFIX}{fp}] for division `{div_name}`: {shown}. "
        "Review open handoffs, ready backlog and the division garden digest. "
        "Dispatch authorized ready work without waiting for the owner. Dispatch independent work in parallel "
        "this turn as RAM, quota and the review limit allow. Serialize only tasks that edit the same files "
        "or depend on an unmerged prerequisite. "
        "Use a time-boxed batch only if the owner requests one. Respect holds, "
        "close completed handoffs and briefs, and continue until nothing is ready. "
        f"{advice}Use agent-ops dispatch-batch for independent tasks. Continue unaffected items after any refusal. "
        f"For `ready-work:{div_name}:{fp}`, title the decision brief `Ready-work check {fp} ...`, "
        "put the key alone on its first line without backticks, then one "
        "`defer REASON REFERENCE ITEM` line per waiting item. Use dependency with an open handoff or blocker, authority with an open decision, "
        "capacity with a queue ID, or worker with an active build ID. Copy ITEM from Ready item IDs. To acknowledge, run "
        "`agent-ops handoff ack` with `--dispatched ID` for each dispatch you "
        "launched or `--hold ID` for an exact-file hold; a bare ack is refused."
        f"{_ITEM_IDS_MARK}{json.dumps({'items': [item_id(item) for item in items]})}"
    )
