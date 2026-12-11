"""Deterministic multi-host token and cache-efficiency telemetry for Agent Ops."""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, divisions_match
from agent_ops.jsontypes import is_list
from agent_ops.token_usage_attribute import (
    UnitAttribution as UnitAttribution,
)
from agent_ops.token_usage_attribute import (
    attribute_dispatch as attribute_dispatch,
)
from agent_ops.token_usage_attribute import (
    attribute_unit as attribute_unit,
)
from agent_ops.token_usage_loader import (
    append_division_digests as append_division_digests,
)
from agent_ops.token_usage_loader import (
    load_session_records as load_session_records,
)
from agent_ops.token_usage_parsers import (
    detect_host as detect_host,
)
from agent_ops.token_usage_parsers import (
    parse_lines as parse_lines,
)
from agent_ops.token_usage_parsers import (
    parse_transcript as parse_transcript,
)
from agent_ops.token_usage_render import (
    append_markdown as append_markdown,
)
from agent_ops.token_usage_render import (
    garden_summary_line as garden_summary_line,
)
from agent_ops.token_usage_render import (
    load_policy as load_policy,
)
from agent_ops.token_usage_render import (
    render_human_summary as render_human_summary,
)
from agent_ops.token_usage_render import (
    render_markdown_section as render_markdown_section,
)
from agent_ops.token_usage_report import (
    GroupSummary as GroupSummary,
)
from agent_ops.token_usage_report import (
    OutlierFinding as OutlierFinding,
)
from agent_ops.token_usage_report import (
    UsageReport as UsageReport,
)
from agent_ops.token_usage_report import (
    build_report as build_report,
)
from agent_ops.token_usage_report import (
    collect_outlier_findings as collect_outlier_findings,
)
from agent_ops.token_usage_report import (
    report_to_dict as report_to_dict,
)
from agent_ops.token_usage_report import (
    scoped_report as scoped_report,
)
from agent_ops.token_usage_store import (
    HookCapture as HookCapture,
)
from agent_ops.token_usage_store import (
    record_hook_transcript as record_hook_transcript,
)
from agent_ops.token_usage_store import (
    save_session_record as save_session_record,
)
from agent_ops.token_usage_types import (
    DEFAULT_CACHE_HIT_THRESHOLD as DEFAULT_CACHE_HIT_THRESHOLD,
)
from agent_ops.token_usage_types import (
    DEFAULT_MIN_TURNS as DEFAULT_MIN_TURNS,
)
from agent_ops.token_usage_types import (
    HOSTS as HOSTS,
)
from agent_ops.token_usage_types import (
    ParsedTranscript as ParsedTranscript,
)
from agent_ops.token_usage_types import (
    SessionRecord as SessionRecord,
)
from agent_ops.token_usage_types import (
    TokenBuckets as TokenBuckets,
)
from agent_ops.token_usage_types import (
    TranscriptBinding as TranscriptBinding,
)
from agent_ops.token_usage_types import (
    TurnUsage as TurnUsage,
)
from agent_ops.token_usage_types import (
    UsagePolicy as UsagePolicy,
)
from agent_ops.token_usage_types import (
    combine_buckets as combine_buckets,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

_SINCE_RE = re.compile(r"^(\d+(?:\.\d+)?)([smhd])$", re.IGNORECASE)
_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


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


@dataclass(frozen=True)
class GardenUsageScope:
    """Scope parameters for collecting token usage inside a garden sweep."""

    since: str = "24h"
    target_div: divisions.Division | None = None
    explicit_repos: tuple[Path, ...] = ()
    loaded_divisions: Mapping[str, divisions.Division] | None = None
    threshold: float | None = None
    now: float | None = None
    state_dir: Path | None = None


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


def _effective_policy(
    query: UsageQuery, config_path: Path | None = None
) -> UsagePolicy:
    base = load_policy(config_path)
    threshold = base.cache_hit_threshold if query.threshold is None else query.threshold
    if not (0.0 <= threshold <= 1.0):
        raise ValueError(
            f"cache hit threshold must be between 0.0 and 1.0, got {threshold!r}"
        )
    min_turns = base.min_turns if query.min_turns is None else query.min_turns
    if min_turns < 1:
        raise ValueError(f"min turns must be >= 1, got {min_turns!r}")
    return UsagePolicy(cache_hit_threshold=threshold, min_turns=min_turns)


def _allowed_divisions(
    query_div: str | None, loaded: Mapping[str, divisions.Division]
) -> set[str] | None:
    if not query_div:
        return None
    matched = divisions.find_division(query_div, loaded)
    if matched is not None:
        return set(divisions_match.descendant_names(matched.name, loaded))
    return {query_div}


def _matches_query(
    rec: SessionRecord,
    query: UsageQuery,
    allowed_divs: set[str] | None,
    repo_names: set[str] | None,
) -> bool:
    if allowed_divs is not None and rec.division not in allowed_divs:
        return False
    if repo_names is not None and rec.repo not in repo_names:
        return False
    if query.run_id and rec.run_id != query.run_id:
        return False
    if query.host and rec.host != query.host.lower():
        return False
    return not (query.model and rec.model != query.model)


def collect_report(
    query: UsageQuery,
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    config_path: Path | None = None,
    loaded_divisions: Mapping[str, divisions.Division] | None = None,
) -> UsageReport:
    """Collect, filter, group, and check session token usage for ``query``."""
    moment = time.time() if now is None else now
    cutoff = parse_since_cutoff(query.since, moment)
    policy = _effective_policy(query, config_path)
    loaded = (
        divisions.load_divisions() if loaded_divisions is None else loaded_divisions
    )
    allowed_divs = _allowed_divisions(query.division, loaded)
    repo_names = {Path(query.repo).name} if query.repo else None
    records = load_session_records(
        cutoff, state_dir=state_dir, transcripts=query.transcripts, now=moment
    )
    filtered = [
        rec for rec in records if _matches_query(rec, query, allowed_divs, repo_names)
    ]
    return build_report(filtered, since=query.since, policy=policy)


def usage_for_garden(scope: GardenUsageScope) -> UsageReport:
    """Build a garden-scoped token & cache-efficiency report."""
    moment = time.time() if scope.now is None else scope.now
    cutoff = parse_since_cutoff(scope.since, moment)
    query = UsageQuery(
        since=scope.since,
        division=scope.target_div.name if scope.target_div is not None else None,
        threshold=scope.threshold,
    )
    policy = _effective_policy(query)
    loaded = (
        divisions.load_divisions()
        if scope.loaded_divisions is None
        else scope.loaded_divisions
    )
    allowed_divs = _allowed_divisions(query.division, loaded)
    repo_names = (
        {p.name for p in scope.explicit_repos} if scope.explicit_repos else None
    )
    records = load_session_records(cutoff, state_dir=scope.state_dir, now=moment)
    filtered = [
        rec for rec in records if _matches_query(rec, query, allowed_divs, repo_names)
    ]
    return build_report(filtered, since=scope.since, policy=policy)


def configure_usage_parser(cmd: argparse.ArgumentParser) -> None:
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
        "--host", choices=HOSTS, default=None, help="filter to one host"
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


def _opt_str(args: argparse.Namespace, attr: str) -> str | None:
    raw: object = getattr(args, attr, None)
    return raw if isinstance(raw, str) and raw else None


def query_from_args(args: argparse.Namespace) -> UsageQuery:
    """Build ``UsageQuery`` from parsed ``agent-ops usage`` CLI args."""
    raw_t: object = getattr(args, "transcripts", None)
    tpaths = (
        tuple(Path(p) for p in raw_t if isinstance(p, str) and p)
        if is_list(raw_t)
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


def cmd_usage_args(args: argparse.Namespace, moment: float | None = None) -> int:
    """CLI entry point for ``agent-ops usage``."""
    query = query_from_args(args)
    try:
        report = collect_report(query, now=moment)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    if query.json_out:
        body = json.dumps(
            report_to_dict(report, include_turns=query.include_turns), indent=2
        )
        _ = sys.stdout.write(body + "\n")
    else:
        _ = sys.stdout.write(render_human_summary(report))
    return 0
