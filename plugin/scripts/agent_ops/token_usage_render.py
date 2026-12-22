"""Markdown and human-readable text rendering for token & cache-efficiency reports."""

from __future__ import annotations

import os
import tomllib
from typing import TYPE_CHECKING, cast

from agent_ops import paths
from agent_ops.token_usage_types import (
    DEFAULT_CACHE_HIT_THRESHOLD,
    DEFAULT_MIN_TURNS,
    UsagePolicy,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.token_usage_report import GroupSummary, UsageReport

_THRESHOLD_ENV = "AGENT_OPS_CACHE_HIT_THRESHOLD"
_MAX_RUN_ROWS = 15


def _float_in_unit_interval(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    val: float | None = None
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            val = float(raw.strip())
        except ValueError:
            return None
    return val if val is not None and 0.0 <= val <= 1.0 else None


def _table_section(raw: Mapping[str, object], key: str) -> Mapping[str, object]:
    sec = raw.get(key)
    if not isinstance(sec, dict):
        return {}
    items = cast("dict[object, object]", sec)
    return {str(k): v for k, v in items.items()}


def _policy_table(source: Path) -> Mapping[str, object]:
    if not source.is_file():
        return {}
    try:
        raw: Mapping[str, object] = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    return _table_section(raw, "garden") or _table_section(raw, "usage")


def load_policy(
    config_path: Path | None = None, *, environ: Mapping[str, str] | None = None
) -> UsagePolicy:
    """Load cache-efficiency outlier thresholds from config.toml and env."""
    table = _policy_table(paths.config_file() if config_path is None else config_path)
    parsed_t = _float_in_unit_interval(table.get("cache_hit_threshold"))
    env_t = _float_in_unit_interval(
        (os.environ if environ is None else environ).get(_THRESHOLD_ENV)
    )
    threshold = next(
        (v for v in (env_t, parsed_t) if v is not None), DEFAULT_CACHE_HIT_THRESHOLD
    )
    mt = table.get("cache_hit_min_turns")
    min_turns = (
        mt
        if isinstance(mt, int) and not isinstance(mt, bool) and mt >= 1
        else DEFAULT_MIN_TURNS
    )
    return UsagePolicy(cache_hit_threshold=threshold, min_turns=min_turns)


def _fmt_opt(val: int | None) -> str:
    return "-" if val is None else f"{val:,}"


def _fmt_rate(rate: float) -> str:
    return f"{rate * 100.0:.1f}%"


def _md_group_table(
    title: str,
    groups: Mapping[str, GroupSummary],
    *,
    limit: int | None = None,
    window: str = "",
) -> list[str]:
    if not groups:
        return []
    lines = [
        f"### {title}",
        "",
        "| Group | Sessions | Turns | Total Input | Cache Read | Cache Write | Uncached | Output | Reasoning | Hit Rate |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    items = list(groups.items())
    omitted = 0
    if limit is not None and len(items) > limit:
        items.sort(key=lambda pair: (-pair[1].buckets.total_input, pair[0]))
        omitted = len(items) - limit
        items = items[:limit]
    for name, summary in items:
        b = summary.buckets
        lines.append(
            f"| `{name}` | {summary.sessions} | {summary.turns} | "
            f"{b.total_input:,} | {b.cache_read:,} | {_fmt_opt(b.cache_write)} | "
            f"{b.uncached_input:,} | {b.output:,} | {_fmt_opt(b.reasoning)} | "
            f"{_fmt_rate(b.cache_hit_rate)} |"
        )
    lines.append("")
    if omitted:
        lines.extend([f"{omitted} more; run agent-ops usage --since {window}", ""])
    return lines


def render_markdown_section(report: UsageReport) -> str:
    """Render the ``## Token & cache efficiency`` Markdown section for garden digests."""
    if not report.sessions:
        return ""
    tot = report.totals
    b = tot.buckets
    lines = [
        "## Token & cache efficiency",
        "",
        (
            f"- **Totals** (window `{report.since}`, threshold `<{report.threshold * 100:.0f}%` "
            f"on `{report.min_turns}+` turns): {tot.sessions} session(s), {tot.turns} turns, "
            f"{b.total_input:,} total input ({b.cache_read:,} cache read, "
            f"{b.uncached_input:,} uncached, cache write {_fmt_opt(b.cache_write)}), "
            f"{b.output:,} output, reasoning {_fmt_opt(b.reasoning)}, "
            f"**{_fmt_rate(b.cache_hit_rate)}** cache hit rate."
        ),
        "",
    ]
    if report.outliers:
        lines.extend(["### Low-cache-hit outliers", ""])
        lines.extend(f"- {item.finding_line()}" for item in report.outliers)
        lines.append("")
    for heading, groups, limit in (
        ("By division", report.by_division, None),
        ("By repo", report.by_repo, None),
        ("By run/dispatch", report.by_run, _MAX_RUN_ROWS),
        ("By host", report.by_host, None),
        ("By model", report.by_model, None),
    ):
        lines.extend(_md_group_table(heading, groups, limit=limit, window=report.since))
    return "\n".join(lines)


def _text_group_lines(title: str, groups: Mapping[str, GroupSummary]) -> list[str]:
    if not groups:
        return []
    lines = [f"{title}:"]
    for name, summary in groups.items():
        b = summary.buckets
        lines.append(
            f"  {name}: {summary.sessions}s/{summary.turns}t "
            f"in={b.total_input:,} read={b.cache_read:,} "
            f"uncached={b.uncached_input:,} write={_fmt_opt(b.cache_write)} "
            f"out={b.output:,} reason={_fmt_opt(b.reasoning)} "
            f"hit={_fmt_rate(b.cache_hit_rate)}"
        )
    return lines


def render_human_summary(report: UsageReport) -> str:
    """Render a compact terminal summary for ``agent-ops usage``."""
    tot = report.totals
    b = tot.buckets
    if not report.sessions:
        return (
            f"usage (window {report.since}): no sessions recorded "
            f"(outlier threshold <{report.threshold * 100:.0f}% on {report.min_turns}+ turns)\n"
        )
    lines = [
        (
            f"usage (window {report.since}, {tot.sessions} session(s), {tot.turns} turns): "
            f"total_input={b.total_input:,} cache_read={b.cache_read:,} "
            f"uncached={b.uncached_input:,} cache_write={_fmt_opt(b.cache_write)} "
            f"output={b.output:,} reasoning={_fmt_opt(b.reasoning)} "
            f"cache_hit_rate={_fmt_rate(b.cache_hit_rate)}"
        )
    ]
    for title, groups in (
        ("by division", report.by_division),
        ("by repo", report.by_repo),
        ("by run/dispatch", report.by_run),
        ("by host", report.by_host),
        ("by model", report.by_model),
    ):
        lines.extend(_text_group_lines(title, groups))
    if report.outliers:
        lines.append(
            f"low-cache-hit outliers (<{report.threshold * 100:.0f}%, {report.min_turns}+ turns):"
        )
        lines.extend(f"  ! {item.finding_line()}" for item in report.outliers)
    return "\n".join(lines) + "\n"


def append_markdown(base_markdown: str, report: UsageReport) -> str:
    """Append the token telemetry Markdown section when ``report`` has sessions."""
    section = render_markdown_section(report)
    if not section:
        return base_markdown
    return f"{base_markdown.rstrip()}\n\n{section}"


def garden_summary_line(report: UsageReport | None) -> str:
    """Return a one-line token/cache summary for ``agent-ops garden`` stdout."""
    if report is None or not report.sessions:
        return ""
    tot = report.totals
    b = tot.buckets
    return (
        f"usage: {tot.sessions} session(s), {tot.turns} turns, "
        f"{b.total_input:,} input, {_fmt_rate(b.cache_hit_rate)} cache hit, "
        f"{len(report.outliers)} outlier(s)\n"
    )
