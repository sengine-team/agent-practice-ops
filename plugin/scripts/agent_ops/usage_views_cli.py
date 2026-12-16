"""Parse usage command options for the standard and opt-in views."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs

from agent_ops.usage_views import (
    add_breakdown_flags,
    breakdown_section,
    render_breakdowns,
)

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace
    from collections.abc import Mapping

    from agent_ops.usage_views import BreakdownSelection


_SINCE_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd])$", re.IGNORECASE)
_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def parse_since_cutoff(since: str, now: float) -> float | None:
    """Resolve ``since`` (e.g. ``24h``, ``7d``, or ``all``) to an epoch cutoff."""
    cleaned = since.strip()
    if cleaned.lower() == "all":
        return None
    match = _SINCE_RE.match(cleaned)
    if not match:
        raise ValueError(
            f"invalid --since duration {since!r}; use e.g. 24h, 7d, or all"
        )
    return now - float(match.group(1)) * _UNITS[match.group(2).lower()]


@dataclass(frozen=True)
class UsageQuery:
    """Filter and threshold options for ``agent-ops usage`` and garden reports."""

    since: str = "24h"
    division: str | None = None
    repo: str | None = None
    run_id: str | None = None
    host: str | None = None
    model: str | None = None
    threshold: float | None = None
    min_turns: int | None = None
    transcripts: tuple[Path, ...] = ()
    json_out: bool = False
    include_turns: bool = False


def configure_usage_parser(cmd: ArgumentParser, hosts: tuple[str, ...]) -> None:
    """Register ``agent-ops usage`` CLI flags."""
    _ = cmd.add_argument(
        "--since", default="24h", help="lookback window (e.g. 6h, 24h, 7d, all)"
    )
    _ = cmd.add_argument("--division", default=None, help="filter to one division")
    _ = cmd.add_argument("--repo", default=None, help="filter to one repo name or path")
    _ = cmd.add_argument(
        "--run", dest="run_id", default=None, help="filter to run or dispatch id"
    )
    _ = cmd.add_argument(
        "--host", choices=hosts, default=None, help="filter to one host"
    )
    _ = cmd.add_argument("--model", default=None, help="filter to one model name")
    _ = cmd.add_argument(
        "--min-cache-hit-rate",
        dest="threshold",
        type=float,
        default=None,
        help="flag multi-turn sessions below this cache hit rate (0.0-1.0, default 0.60)",
    )
    _ = cmd.add_argument(
        "--min-turns",
        dest="min_turns",
        type=int,
        default=None,
        help="minimum turns for multi-turn outlier flagging (default 2)",
    )
    _ = cmd.add_argument(
        "--transcript",
        dest="transcripts",
        action="append",
        default=None,
        help="parse specific transcript file(s) directly (repeatable)",
    )
    _ = cmd.add_argument(
        "--turns",
        dest="include_turns",
        action="store_true",
        help="include per-turn bucket breakdown in --json output",
    )
    _ = cmd.add_argument("--json", dest="json_out", action="store_true")
    add_breakdown_flags(cmd)


def _opt_str(args: Namespace, attr: str) -> str | None:
    raw: object = getattr(args, attr, None)
    return raw if isinstance(raw, str) and raw else None


def _is_array(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def query_from_args(args: Namespace) -> UsageQuery:
    """Build ``UsageQuery`` from parsed ``agent-ops usage`` CLI args."""
    raw_t: object = getattr(args, "transcripts", None)
    tpaths = (
        tuple(Path(p) for p in raw_t if isinstance(p, str) and p)
        if _is_array(raw_t)
        else ()
    )
    thresh_raw: object = getattr(args, "threshold", None)
    thresh = float(thresh_raw) if isinstance(thresh_raw, (int, float)) else None
    min_raw: object = getattr(args, "min_turns", None)
    min_turns = int(min_raw) if isinstance(min_raw, int) else None
    return UsageQuery(
        since=str(getattr(args, "since", None) or "24h"),
        division=_opt_str(args, "division"),
        repo=_opt_str(args, "repo"),
        run_id=_opt_str(args, "run_id"),
        host=_opt_str(args, "host"),
        model=_opt_str(args, "model"),
        threshold=thresh,
        min_turns=min_turns,
        transcripts=tpaths,
        json_out=bool(getattr(args, "json_out", False)),
        include_turns=bool(getattr(args, "include_turns", False)),
    )


def render_usage_json(
    legacy: dict[str, object],
    selection: BreakdownSelection,
    sections: Mapping[str, object],
) -> str:
    return (
        json.dumps({**legacy, **breakdown_section(selection, sections)}, indent=2)
        + "\n"
    )


def render_usage_text(
    summary: str, selection: BreakdownSelection, sections: Mapping[str, object]
) -> str:
    return summary + "".join(
        line + "\n" for line in render_breakdowns(selection, sections)
    )
