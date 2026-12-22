"""Shared context filtering, pagination, preview truncation, and summary helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops.brief_records import is_heartbeat_brief
from agent_ops.jsontypes import JsonObject

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

    from agent_ops.brief_records import Brief

DEFAULT_LIST_LIMIT = 25
DEFAULT_PREVIEW_CHARS = 140
ACTIONABLE_SEVERITIES: frozenset[str] = frozenset({"blocker", "decision"})


@dataclass(frozen=True)
class BriefFilterResult:
    """Filtered briefs plus exact counts omitted by deterministic context rules."""

    items: tuple[Brief, ...]
    collapsed_counts: dict[str, int]
    omitted_heartbeats: int = 0
    omitted_info: int = 0
    omitted_superseded: int = 0

    def omitted_notes(self) -> list[str]:
        notes: list[str] = []
        if self.omitted_info:
            notes.append(f"{self.omitted_info:,} routine info")
        if self.omitted_heartbeats:
            notes.append(f"{self.omitted_heartbeats:,} heartbeats")
        if self.omitted_superseded:
            notes.append(f"{self.omitted_superseded:,} superseded")
        return notes


def _brief_subject_key(brief: Brief) -> tuple[str, ...]:
    if brief.key:
        return (brief.division, "key", brief.key)
    if brief.run_id:
        return (brief.division, "run", brief.run_id)
    normalized = " ".join(brief.title.lower().split())
    return (brief.division, "subject", brief.repo.lower(), normalized)


@dataclass(frozen=True)
class BriefListPolicy:
    selected: str
    unfiltered: bool
    actionable_only: bool
    include_heartbeats: bool
    has_explicit_filter: bool


def build_brief_policy(
    selected: str,
    *,
    show_all: bool,
    filters: tuple[bool, bool],
    target_none: bool,
    has_explicit_filter: bool,
) -> BriefListPolicy:
    for_oversee, include_heartbeats = filters
    unfiltered = show_all or selected == "resolved"
    actionable = for_oversee or (
        target_none and not unfiltered and not has_explicit_filter
    )
    return BriefListPolicy(
        selected=selected,
        unfiltered=unfiltered,
        actionable_only=actionable,
        include_heartbeats=include_heartbeats,
        has_explicit_filter=has_explicit_filter,
    )


def view_from_brief_args(args: argparse.Namespace) -> ListView:
    raw_limit: object = getattr(args, "limit", None)
    return ListView(
        offset=getattr(args, "offset", 0),
        limit=raw_limit if isinstance(raw_limit, int) else None,
        full=bool(getattr(args, "full", False)),
        show_all=bool(getattr(args, "include_resolved", False)),
        json_out=bool(getattr(args, "json_out", False)),
    )


def filter_context_briefs(
    items: list[Brief],
    *,
    include_heartbeats: bool = False,
    actionable_only: bool = False,
    collapse_duplicates: bool = True,
) -> BriefFilterResult:
    """Filter heartbeats, routine info (for oversee), and collapse superseded items."""
    omitted_hb = 0
    omitted_info = 0
    omitted_dup = 0
    kept: list[Brief] = []
    counts: dict[str, int] = {}
    seen: dict[tuple[str, ...], str] = {}
    for brief in items:
        if not include_heartbeats and is_heartbeat_brief(brief):
            omitted_hb += 1
            continue
        if actionable_only and brief.severity not in ACTIONABLE_SEVERITIES:
            omitted_info += 1
            continue
        if collapse_duplicates:
            key = _brief_subject_key(brief)
            if key in seen:
                counts[seen[key]] = counts.get(seen[key], 1) + 1
                omitted_dup += 1
                continue
            seen[key] = brief.id
            counts[brief.id] = 1
        kept.append(brief)
    return BriefFilterResult(tuple(kept), counts, omitted_hb, omitted_info, omitted_dup)


@dataclass(frozen=True)
class ListView:
    """Display options shared by bounded list commands."""

    limit: int | None = None
    full: bool = False
    show_all: bool = False
    json_out: bool = False
    offset: int = 0


DEFAULT_VIEW = ListView()


def non_negative_int(raw: str) -> int:
    """Argparse type requiring a non-negative integer."""
    value = int(raw)
    if value < 0:
        msg = "must be >= 0"
        raise ValueError(msg)
    return value


def add_bounded_list_args(
    parser: argparse.ArgumentParser,
    *,
    include_all: bool = False,
    all_help: str = "show all items including historical/filtered records without limit",
) -> None:
    """Register ``--limit`` and ``--full`` (and optionally ``--all``) on a list parser."""
    _ = parser.add_argument(
        "--limit",
        type=non_negative_int,
        default=None,
        metavar="N",
        help=f"secondary safety cap on items shown (default {DEFAULT_LIST_LIMIT}; 0 for unlimited)",
    )
    _ = parser.add_argument(
        "--full", action="store_true", help="show full untruncated detail text"
    )
    if include_all:
        _ = parser.add_argument(
            "--all", dest="show_all", action="store_true", help=all_help
        )


def env_division(environ: Mapping[str, str] | None = None) -> str:
    """Return the active division from environment variables, or empty string."""
    env = os.environ if environ is None else environ
    return (
        env.get("AGENT_OPS_DIVISION", "").strip()
        or env.get("AGENT_RUNS_DIVISION", "").strip()
    )


def resolve_limit(limit: int | None, *, show_all: bool = False) -> int:
    """Return effective item cap (0 means unlimited)."""
    if limit is not None:
        return limit
    return 0 if show_all else DEFAULT_LIST_LIMIT


def slice_newest[ItemT](
    items: Sequence[ItemT],
    *,
    limit: int | None = None,
    show_all: bool = False,
) -> tuple[list[ItemT], int]:
    """Slice an already newest-first sequence to the effective limit and return total count."""
    total = len(items)
    cap = resolve_limit(limit, show_all=show_all)
    if cap == 0 or total <= cap:
        return list(items), total
    return list(items[:cap]), total


def preview_text(
    text: str,
    *,
    full: bool = False,
    max_chars: int = DEFAULT_PREVIEW_CHARS,
) -> str:
    """Render text as full text or a concise single-line preview capped at ``max_chars``."""
    if full:
        return text
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    cutoff = max(1, max_chars - 3)
    return f"{collapsed[:cutoff].rstrip()}..."


def summary_footer(
    shown: int,
    total: int,
    label: str,
    *,
    omitted_notes: Sequence[str] = (),
    hint: str = "pass --limit N, --all, or --division <name>",
) -> str | None:
    """Return a concise summary footer when items were omitted or capped, else None."""
    parts: list[str] = []
    older = total - shown
    if older > 0:
        parts.append(f"{older:,} older")
    parts.extend(note for note in omitted_notes if note)
    if not parts:
        return None
    detail = ", ".join(parts)
    if total == 0:
        return f"No {label} ({detail} omitted; {hint})."
    return f"Showing {shown:,} of {total:,} {label} ({detail} omitted; {hint})"


def approval_note(row: Mapping[str, object]) -> str:
    """Name who approved a decision row, from its approval receipt."""
    stamp = row.get("approval")
    if not isinstance(stamp, JsonObject):
        return ""
    tier, by, ref = (str(stamp.get(key, "")) for key in ("tier", "by", "evidence"))
    return f" (approved: {tier} {by}, {ref})"
