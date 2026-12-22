"""Deterministic multi-host token and cache-efficiency telemetry for Agent Ops."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    divisions,
    divisions_match,
    usage_breakdowns,
    usage_events_io,
    usage_views,
    usage_views_cli,
)
from agent_ops.token_usage_attribute import (
    UnitAttribution as UnitAttribution,
)
from agent_ops.token_usage_attribute import (
    attribute_dispatch as attribute_dispatch,
)
from agent_ops.token_usage_attribute import (
    attribute_unit as attribute_unit,
)
from agent_ops.token_usage_codec import parse_timestamp as parse_timestamp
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
    TranscriptBinding as TranscriptBinding,
)
from agent_ops.token_usage_types import (
    TurnUsage as TurnUsage,
)
from agent_ops.token_usage_types import (
    UsagePolicy as UsagePolicy,
)
from agent_ops.usage_breakdown_values import TokenBuckets as TokenBuckets
from agent_ops.usage_breakdown_values import combine_buckets as combine_buckets
from agent_ops.usage_views_cli import UsageQuery as UsageQuery
from agent_ops.usage_views_cli import parse_since_cutoff as parse_since_cutoff
from agent_ops.usage_views_cli import query_from_args as query_from_args

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping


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
    preview_repos: tuple[Path, ...] | None = None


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
    return _collect(
        query,
        GardenUsageScope(
            now=now, state_dir=state_dir, loaded_divisions=loaded_divisions
        ),
        config_path,
    )


def _collect(
    query: UsageQuery, scope: GardenUsageScope, config_path: Path | None = None
) -> UsageReport:
    moment = time.time() if scope.now is None else scope.now
    cutoff = parse_since_cutoff(query.since, moment)
    policy = load_policy(config_path).with_overrides(query.threshold, query.min_turns)
    loaded = (
        divisions.load_divisions()
        if scope.loaded_divisions is None
        else scope.loaded_divisions
    )
    allowed_divs = _allowed_divisions(query.division, loaded)
    repo_names = (
        {Path(query.repo).name}
        if query.repo
        else {p.name for p in scope.explicit_repos} or None
    )
    records = load_session_records(
        cutoff,
        state_dir=scope.state_dir,
        transcripts=query.transcripts,
        now=moment,
        preview_repos=scope.preview_repos,
    )
    return build_report(
        [
            rec
            for rec in records
            if _matches_query(rec, query, allowed_divs, repo_names)
        ],
        since=query.since,
        policy=policy,
    )


def usage_for_garden(scope: GardenUsageScope) -> UsageReport:
    """Build a garden-scoped token & cache-efficiency report."""
    return _collect(
        UsageQuery(
            since=scope.since,
            division=scope.target_div.name if scope.target_div is not None else None,
            threshold=scope.threshold,
        ),
        scope,
    )


def configure_usage_parser(cmd: argparse.ArgumentParser) -> None:
    """Register the standard usage options and optional breakdowns."""
    usage_views_cli.configure_usage_parser(cmd, HOSTS)


def _session_breakdown(
    rec: SessionRecord, selection: usage_views.BreakdownSelection
) -> usage_breakdowns.SessionUsage:
    path = Path(rec.transcript_path)
    turns = rec.turns
    if (selection.context_size or (selection.by_model and rec.host == "grok")) and any(
        t.context is None for t in turns
    ):
        parsed = parse_transcript(path, host=rec.host)
        if parsed.turns == turns:
            turns = parsed.turns
    return usage_breakdowns.SessionUsage(
        host=rec.host,
        session_key=rec.session_key,
        totals=rec.cumulative.usage_totals(rec.model_calls),
        role=usage_breakdowns.classify_role(
            mode=rec.mode,
            standing_role=rec.division,
            session_id=rec.session_id,
        ),
        models=tuple(model for turn in turns for model in turn.model_usage(rec.host))
        if selection.by_model
        else (),
        activity=usage_events_io.read_activity(rec.host, path)
        if selection.by_plugin or selection.by_tool
        else None,
        context=tuple(t.context_observation() for t in turns)
        if selection.context_size
        else (),
    )


def _breakdowns(
    report: UsageReport, selection: usage_views.BreakdownSelection
) -> dict[str, object]:
    if not selection.section_names():
        return {}
    sessions = tuple(_session_breakdown(rec, selection) for rec in report.sessions)
    sections = (
        usage_breakdowns.group_usage(sessions)
        if selection.by_role or selection.by_model
        else {}
    )
    if selection.by_plugin or selection.by_tool:
        sections.update(usage_breakdowns.group_activity(sessions))
    if selection.context_size:
        sections["context_size"] = usage_breakdowns.group_context(sessions)
    return sections


def cmd_usage_args(args: argparse.Namespace, moment: float | None = None) -> int:
    """CLI entry point for ``agent-ops usage``."""
    query = query_from_args(args)
    try:
        report = collect_report(query, now=moment)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    selection = usage_views.BreakdownSelection.from_args(args)
    sections = _breakdowns(report, selection)
    if query.json_out:
        output = usage_views_cli.render_usage_json(
            report_to_dict(report, include_turns=query.include_turns),
            selection,
            sections,
        )
    else:
        output = usage_views_cli.render_usage_text(
            render_human_summary(report), selection, sections
        )
    _ = sys.stdout.write(output)
    return 0
