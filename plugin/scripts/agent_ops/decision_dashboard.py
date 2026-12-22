"""Read-only waiting-decisions dashboard CLI, grouping, and watch runner."""

from __future__ import annotations

import math
import sys
import time
from dataclasses import asdict, dataclass
from itertools import count
from typing import TYPE_CHECKING

from agent_ops import divisions, handoffs, list_format
from agent_ops.decision_dashboard_classify import (
    TIERS,
    DashboardItem,
    TierName,
    item_from_row,
    item_from_unobserved_brief,
)
from agent_ops.decision_dashboard_render import (
    format_age,
    render_json,
    render_text,
    watch_frame,
)
from agent_ops.decision_dashboard_signals import (
    is_waiting_row,
    text_field,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Sequence

    from agent_ops.brief_records import Brief
    from agent_ops.handoffs import Handoff
    from agent_ops.jsontypes import JsonObject

__all__ = [
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_STALE_HOURS",
    "SCHEMA_VERSION",
    "TIERS",
    "DashboardItem",
    "DashboardOptions",
    "DashboardSnapshot",
    "TierGroup",
    "TierName",
    "WatchRuntime",
    "build_snapshot",
    "format_age",
    "options_from_args",
    "register",
    "render_json",
    "render_text",
    "run",
]

SCHEMA_VERSION = 1
DEFAULT_INTERVAL_SECONDS = 5.0
DEFAULT_STALE_HOURS = 24.0


@dataclass(frozen=True)
class WatchRuntime:
    """Injectable clock, sleep, flush, and TTY probes for ``--watch`` loops."""

    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    flush: Callable[[], None] | None = None
    is_tty: bool | None = None


@dataclass(frozen=True)
class DashboardOptions:
    """Filtering, staleness, display, and refresh parameters for the dashboard."""

    division: str = ""
    json_out: bool = False
    watch: bool = False
    interval: float = DEFAULT_INTERVAL_SECONDS
    stale_hours: float = DEFAULT_STALE_HOURS
    limit: int | None = None
    show_all: bool = False


@dataclass(frozen=True)
class TierGroup:
    """One escalation level with total counts and displayed items."""

    tier: TierName
    label: str
    count: int
    shown: int
    omitted: int
    items: tuple[DashboardItem, ...]


@dataclass(frozen=True)
class DashboardSnapshot:
    """Full point-in-time snapshot of waiting decisions across all tiers."""

    schema_version: int
    generated_at: float
    division_filter: str | None
    stale_after_seconds: float
    total_waiting: int
    counts: dict[str, int]
    owner_initiated_count: int
    tiers: tuple[TierGroup, ...]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _positive_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        msg = "must be a finite number > 0"
        raise ValueError(msg)
    return value


def register(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops decisions dashboard`` flags."""
    _ = cmd.add_argument("--division", default="", help="filter to one division")
    _ = cmd.add_argument(
        "--json",
        dest="json_out",
        action="store_true",
        help="emit structured JSON (one object per line with --watch)",
    )
    _ = cmd.add_argument(
        "--watch",
        action="store_true",
        help="refresh continuously until interrupted",
    )
    _ = cmd.add_argument(
        "--interval",
        type=_positive_float,
        default=DEFAULT_INTERVAL_SECONDS,
        metavar="SECONDS",
        help=f"refresh interval for --watch (default {DEFAULT_INTERVAL_SECONDS:g}s)",
    )
    _ = cmd.add_argument(
        "--stale-hours",
        type=_positive_float,
        default=DEFAULT_STALE_HOURS,
        metavar="HOURS",
        help=f"hours before unqualified or routed decisions count as stale (default {DEFAULT_STALE_HOURS:g}h)",
    )
    _ = cmd.add_argument(
        "--limit",
        type=list_format.non_negative_int,
        default=None,
        metavar="N",
        help=f"max items shown per tier (default {list_format.DEFAULT_LIST_LIMIT} in text mode; 0 for unlimited)",
    )
    _ = cmd.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="show all waiting items in every tier without truncation",
    )


def _resolve_division_filter(raw: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    matched = divisions.find_division(cleaned, divisions.load_divisions())
    return matched.name if matched is not None else cleaned


def _effective_limit(options: DashboardOptions) -> int:
    if options.show_all:
        return 0
    if options.limit is not None:
        return options.limit
    return 0 if options.json_out else list_format.DEFAULT_LIST_LIMIT


def _sort_key(item: DashboardItem) -> tuple[bool, bool, int, str]:
    return (not item.active, not item.owner_initiated, -item.age_seconds, item.id)


def _group_tiers(
    items: Sequence[DashboardItem], cap: int
) -> tuple[tuple[TierGroup, ...], dict[str, int]]:
    groups: list[TierGroup] = []
    counts: dict[str, int] = {}
    for tier_key, label in TIERS:
        ordered = sorted((i for i in items if i.tier == tier_key), key=_sort_key)
        total = len(ordered)
        shown = ordered[:cap] if cap and total > cap else ordered
        counts[tier_key] = total
        groups.append(
            TierGroup(
                tier=tier_key,
                label=label,
                count=total,
                shown=len(shown),
                omitted=total - len(shown),
                items=tuple(shown),
            )
        )
    return tuple(groups), counts


def _collect_items(
    rows: Sequence[JsonObject],
    open_decision_briefs: Sequence[Brief],
    handoff_items: Sequence[Handoff],
    timing: tuple[float, float],
) -> list[DashboardItem]:
    open_briefs = {b.id: b for b in open_decision_briefs if b.severity == "decision"}
    handoff_index = {h.id: h for h in handoff_items}
    known_ids = {text_field(row, "id") for row in rows}
    collected = [
        item_from_row(row, open_briefs, handoff_index, timing)
        for row in rows
        if is_waiting_row(row)
    ]
    collected.extend(
        item_from_unobserved_brief(brief, handoff_index, timing)
        for brief in open_briefs.values()
        if brief.id not in known_ids
    )
    return collected


def build_snapshot(
    rows: Sequence[JsonObject],
    open_decision_briefs: Sequence[Brief],
    handoff_items: Sequence[Handoff],
    now: float,
    options: DashboardOptions | None = None,
) -> DashboardSnapshot:
    """Collect, classify, sort, and group all waiting decisions into a snapshot."""
    opts = options or DashboardOptions()
    target_division = _resolve_division_filter(opts.division)
    stale_after = opts.stale_hours * 3600.0
    collected = _collect_items(
        rows, open_decision_briefs, handoff_items, (now, stale_after)
    )
    if target_division is not None:
        collected = [item for item in collected if item.division == target_division]
    groups, counts = _group_tiers(collected, _effective_limit(opts))
    return DashboardSnapshot(
        schema_version=SCHEMA_VERSION,
        generated_at=now,
        division_filter=target_division,
        stale_after_seconds=stale_after,
        total_waiting=len(collected),
        counts=counts,
        owner_initiated_count=sum(1 for item in collected if item.owner_initiated),
        tiers=groups,
    )


def options_from_args(args: argparse.Namespace) -> DashboardOptions:
    """Extract typed dashboard options from parsed CLI arguments."""
    raw_limit: object = getattr(args, "limit", None)
    return DashboardOptions(
        division=str(getattr(args, "division", "") or ""),
        json_out=bool(getattr(args, "json_out", False)),
        watch=bool(getattr(args, "watch", False)),
        interval=float(getattr(args, "interval", DEFAULT_INTERVAL_SECONDS)),
        stale_hours=float(getattr(args, "stale_hours", DEFAULT_STALE_HOURS)),
        limit=raw_limit if isinstance(raw_limit, int) else None,
        show_all=bool(getattr(args, "show_all", False)),
    )


def snapshot_now(
    loaders: tuple[Callable[[], list[JsonObject]], Callable[[], Sequence[Brief]]],
    now: float,
    options: DashboardOptions,
) -> DashboardSnapshot:
    open_briefs = [b for b in loaders[1]() if b.severity == "decision"]
    handoff_items = handoffs.list_handoffs(include_done=True, read_only=True)
    return build_snapshot(loaders[0](), open_briefs, handoff_items, now, options)


def run(
    args: argparse.Namespace,
    now: float,
    out: Callable[[str], None],
    loaders: tuple[Callable[[], list[JsonObject]], Callable[[], Sequence[Brief]]],
    *,
    runtime: WatchRuntime | None = None,
) -> int:
    """Execute one-shot or ``--watch`` dashboard rendering."""
    options = options_from_args(args)
    if not options.watch:
        snap = snapshot_now(loaders, now, options)
        out(render_json(snap) if options.json_out else render_text(snap))
        return 0
    rt = runtime or WatchRuntime()
    tty = sys.stdout.isatty() if rt.is_tty is None else rt.is_tty
    flush = sys.stdout.flush if rt.flush is None else rt.flush
    try:
        for tick in count():
            moment = now if tick == 0 else rt.clock()
            snap = snapshot_now(loaders, moment, options)
            out(watch_frame(snap, options, tty=tty, tick=tick))
            flush()
            rt.sleep(options.interval)
    except KeyboardInterrupt:
        return 0
    return 0
