"""Text, JSON, and watch-frame rendering for the waiting-decisions dashboard."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_ops import list_format
from agent_ops.decision_dashboard_signals import TIERS

if TYPE_CHECKING:
    from agent_ops.decision_dashboard import (
        DashboardOptions,
        DashboardSnapshot,
        TierGroup,
    )
    from agent_ops.decision_dashboard_classify import DashboardItem


def format_age(age_seconds: int) -> str:
    """Format a non-negative age in seconds into a compact duration label."""
    seconds = max(0, age_seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, rem_minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {rem_minutes}m" if rem_minutes else f"{hours}h"
    days, rem_hours = divmod(hours, 24)
    return f"{days}d {rem_hours}h" if rem_hours else f"{days}d"


def _item_badges(item: DashboardItem) -> str:
    extra = (
        f"[{item.reason}]"
        if item.tier == "unrouted/stale"
        else ("[STALE]" if item.stale else "")
    )
    tags = [
        tag
        for tag in (
            "[ACTIVE]" if item.active else "",
            "[OWNER]" if item.owner_initiated else "",
            extra,
        )
        if tag
    ]
    return f"{' '.join(tags)} " if tags else ""


def _format_item_lines(item: DashboardItem) -> list[str]:
    prefix = "* " if item.active else "  "
    repo = item.repo or "-"
    title = list_format.preview_text(item.title, max_chars=120)
    return [
        f"  {prefix}{_item_badges(item)}{item.id}  age={item.age}  div={item.division}  repo={repo}  {title}",
        f"      next: {item.next_action}",
    ]


def _render_group(group: TierGroup) -> list[str]:
    lines = ["", f"== {group.label} ({group.count}) =="]
    for item in group.items:
        lines.extend(_format_item_lines(item))
    if group.omitted > 0:
        lines.append(
            f"    ... +{group.omitted} more in {group.tier} (pass --all or --limit 0)"
        )
    return lines


def render_text(snapshot: DashboardSnapshot) -> str:
    """Render a compact terminal dashboard grouped by escalation level."""
    tier_summary = " | ".join(
        f"{tier}: {snapshot.counts.get(tier, 0)}" for tier, _ in TIERS
    )
    scope = f" [{snapshot.division_filter}]" if snapshot.division_filter else ""
    header = (
        f"Waiting Decisions Dashboard{scope} — {snapshot.total_waiting} waiting "
        f"({tier_summary} | owner-initiated: {snapshot.owner_initiated_count})"
    )
    if snapshot.total_waiting == 0:
        return f"{header}\nNo waiting decisions."
    lines = [header]
    for group in (g for g in snapshot.tiers if g.count):
        lines.extend(_render_group(group))
    return "\n".join(lines)


def render_json(snapshot: DashboardSnapshot, *, compact: bool = False) -> str:
    """Serialize a dashboard snapshot as pretty JSON or compact NDJSON."""
    if compact:
        return json.dumps(snapshot.to_dict(), separators=(",", ":"))
    return json.dumps(snapshot.to_dict(), indent=2)


def watch_frame(
    snapshot: DashboardSnapshot,
    options: DashboardOptions,
    *,
    tty: bool,
    tick: int,
) -> str:
    """Format one refresh frame for ``--watch`` in JSON or terminal text mode."""
    if options.json_out:
        return render_json(snapshot, compact=True)
    prefix = "\x1b[2J\x1b[H" if tty else ("\n" * bool(tick))
    return f"{prefix}{render_text(snapshot)}"


def sort_key(item: DashboardItem) -> tuple[int, bool, float, str]:
    """Order owner decisions by their owner-facing priority and creation time."""
    priority = {
        "Owner requested": 0,
        "Owner approval": 1,
        "Owner choice": 2,
    }.get(item.priority, 3)
    return (
        priority if item.tier == "owner-required" else 0,
        not item.owner_initiated if item.tier != "owner-required" else False,
        item.created_at if item.created_at > 0 else float("inf"),
        item.id,
    )
