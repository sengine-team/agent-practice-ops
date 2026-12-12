"""Shared context filtering, pagination, preview truncation, and summary helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping, Sequence

DEFAULT_LIST_LIMIT = 25
DEFAULT_PREVIEW_CHARS = 140


@dataclass(frozen=True)
class ListView:
    """Display options shared by bounded list commands."""

    limit: int | None = None
    full: bool = False
    show_all: bool = False
    json_out: bool = False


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
