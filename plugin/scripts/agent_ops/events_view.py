"""Compact actionable filtering and summary rendering for ``agent-ops events``."""

from __future__ import annotations

import collections
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from agent_ops import list_format as list_format
from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

DEFAULT_EVENTS_LIMIT = 50
NOISY_EVENT_KINDS: frozenset[str] = frozenset(
    {
        "adopt",
        "claim",
        "declare",
        "end",
        "goal-continuation",
        "handoff-run",
        "liveness-idle",
        "mode-bound",
        "plan-approved",
        "state-reset",
        "unit-done",
        "unit-merged",
        "units-init",
    }
)


@dataclass(frozen=True)
class _ParsedEvent:
    stamp: float
    kind: str
    line: str
    payload: JsonObject


@dataclass(frozen=True)
class _CollectedEvents:
    items: list[_ParsedEvent]
    counts: collections.Counter[str]
    skipped: int
    omitted_routine: int


def _parse_event(line: str) -> _ParsedEvent | None:
    obj = loads_object(line)
    if obj is None:
        return None
    stamp = obj.get("ts")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    return _ParsedEvent(float(stamp), str(obj.get("kind") or "unknown"), line, obj)


def _collect_events(
    raw_lines: Sequence[str], *, cutoff: float | None, show_all: bool
) -> _CollectedEvents:
    items: list[_ParsedEvent] = []
    counts: collections.Counter[str] = collections.Counter()
    skipped = 0
    omitted_routine = 0
    for line in raw_lines:
        parsed = _parse_event(line)
        if parsed is None:
            skipped += 1
            continue
        if cutoff is not None and parsed.stamp < cutoff:
            continue
        if not show_all and parsed.kind in NOISY_EVENT_KINDS:
            omitted_routine += 1
            continue
        counts[parsed.kind] += 1
        items.append(parsed)
    return _CollectedEvents(items, counts, skipped, omitted_routine)


def _compact_event_line(raw: Mapping[str, object]) -> str:
    stamp = raw.get("ts")
    when = (
        datetime.fromtimestamp(float(stamp), tz=UTC).strftime("%Y-%m-%d %H:%M")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
        else "?"
    )
    kind = str(raw.get("kind") or "event")
    extras = [
        f"{k}={list_format.preview_text(str(v), max_chars=48)}"
        for k, v in raw.items()
        if k not in ("ts", "kind") and v not in ("", None)
    ]
    tail = f" {' '.join(extras[:4])}" if extras else ""
    return f"{when} {kind}{tail}"


def _effective_cap(view: list_format.ListView) -> int:
    if view.limit is not None:
        return view.limit
    return 0 if view.show_all else DEFAULT_EVENTS_LIMIT


def _render_compact(
    collected: _CollectedEvents, window_label: str, view: list_format.ListView
) -> list[str]:
    ordered = [item.payload for item in reversed(collected.items)]
    shown, total = list_format.slice_newest(
        ordered, limit=_effective_cap(view), show_all=view.show_all
    )
    if not ordered and not collected.omitted_routine:
        return []
    kind_summary = ", ".join(f"{k} x{v}" for k, v in collected.counts.most_common(8))
    scope_note = f" ({window_label})" if window_label else ""
    routine = (
        f", {collected.omitted_routine:,} routine omitted"
        if collected.omitted_routine
        else ""
    )
    suffix = f" — {kind_summary}" if kind_summary else ""
    header = f"Events{scope_note}: {total:,} matching{routine}{suffix}"
    out = [header, *(_compact_event_line(obj) for obj in shown)]
    notes = (
        [f"{collected.omitted_routine:,} routine"] if collected.omitted_routine else []
    )
    if total > 0 and (
        footer := list_format.summary_footer(
            len(shown),
            total,
            "events",
            omitted_notes=notes,
            hint="pass --limit N, --all, or --raw",
        )
    ):
        out.append(footer)
    return out


def format_events(
    raw_lines: Sequence[str],
    *,
    cutoff: float | None,
    window_label: str,
    view: list_format.ListView = list_format.DEFAULT_VIEW,
    raw_mode: bool = False,
) -> tuple[list[str], int]:
    """Filter and format JSONL events into compact actionable output or raw lines."""
    collected = _collect_events(raw_lines, cutoff=cutoff, show_all=view.show_all)
    if raw_mode:
        lines = [item.line for item in collected.items]
        cap = _effective_cap(view)
        return (
            lines[-cap:] if cap > 0 and len(lines) > cap else lines
        ), collected.skipped
    return _render_compact(collected, window_label, view), collected.skipped


def configure_events_parser(events: argparse.ArgumentParser) -> None:
    """Register ``agent-ops events`` flags on ``events``."""
    _ = events.add_argument(
        "--since",
        help="lookback length such as 24h or ISO time (default 24h unless --all)",
    )
    _ = events.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="include routine events and disable default 24h window and line cap",
    )
    _ = events.add_argument(
        "--raw",
        action="store_true",
        help="emit raw JSONL lines instead of compact summary",
    )
    _ = events.add_argument(
        "--limit",
        type=list_format.non_negative_int,
        default=None,
        metavar="N",
        help="maximum events to show (default 50; 0 for unlimited)",
    )


def run_events(
    since: str | None,
    *,
    events_path: Path,
    cutoff_fn: Callable[[str], float | None],
    view: list_format.ListView = list_format.DEFAULT_VIEW,
    raw_mode: bool = False,
) -> tuple[int, list[str], str]:
    """Read, filter, and format ``events_path``; return ``(code, out_lines, err)``."""
    effective_since = since if since is not None else (None if view.show_all else "24h")
    cutoff = cutoff_fn(effective_since) if effective_since is not None else None
    if effective_since is not None and cutoff is None:
        return 2, [], f"--since needs a length like 2h or an ISO time, not {since!r}"
    try:
        lines = events_path.read_text().splitlines()
    except FileNotFoundError:
        return 0, [], ""
    label = f"since {effective_since}" if effective_since is not None else "all time"
    rendered, skipped = format_events(
        lines, cutoff=cutoff, window_label=label, view=view, raw_mode=raw_mode
    )
    err = f"skipped {skipped} unreadable line(s) in {events_path}" if skipped else ""
    return 0, rendered, err
