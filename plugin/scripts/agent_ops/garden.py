"""Read-only trace, Sprawl, docs, division briefs, and nightly-review digest."""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    adhoc,
    briefs,
    divisions,
    garden_report,
    interactive,
    paths,
    token_usage,
    wake,
)
from agent_ops.dispatch_worktree import scan_conflicts
from agent_ops.garden_host import (
    ExecFn,
    notify_oversee,
    scan_herdr_agents,
    scan_systemd_failed,
)
from agent_ops.garden_report import GardenOptions as GardenOptions
from agent_ops.garden_scan import (
    default_exec,
    recent_runs,
    scan_events,
    scan_ledgers,
    scan_repo,
)
from agent_ops.runs import atomic_write

if TYPE_CHECKING:
    import argparse


@dataclass(frozen=True)
class GardenDigest:
    """Aggregated findings and rendered Markdown report for one garden run."""

    findings: tuple[str, ...]
    report_path: Path
    markdown: str
    notified: bool = False
    usage: token_usage.UsageReport | None = None


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops garden`` flags including JSON and cache threshold."""
    garden_report.configure_garden_parser(cmd)
    _ = cmd.add_argument("--json", dest="json_out", action="store_true")
    _ = cmd.add_argument(
        "--min-cache-hit-rate",
        dest="cache_hit_threshold",
        type=float,
        default=None,
        help="flag multi-turn sessions below this cache hit rate (0.0-1.0)",
    )


def default_repos(now: float) -> tuple[Path, ...]:
    """Return ``agent-practice-*`` repos plus all repos with runs in the last 7d."""
    found: set[Path] = set()
    base = Path("/mnt/work/projects")
    if base.is_dir():
        found.update(p for p in base.glob("agent-practice-*") if (p / ".git").exists())
    for run in recent_runs(now):
        candidates = [*(run.repos or ()), *([run.units_repo] if run.units_repo else [])]
        for raw in candidates:
            path = Path(raw)
            if (path / ".git").exists():
                found.add(path)
    return tuple(sorted(found))


def scan_nightly_review(review_dir: Path) -> list[str]:
    """Return a finding if the latest nightly knowledge review flagged CHECK/REVERT."""
    if not review_dir.is_dir():
        return []
    reports = sorted(
        p for p in review_dir.glob("*.md") if not p.name.endswith(".prompt.md")
    )
    if not reports:
        return []
    latest = reports[-1]
    first = latest.read_text(encoding="utf-8").splitlines()[:1]
    line = first[0].strip() if first else ""
    if "CHECK" in line or "REVERT" in line:
        return [f"knowledge-nightly-review ({latest.name}): {line}"]
    return []


def _host_findings(
    moment: float,
    cutoff: float,
    events_path: Path | None,
    nightly_dir: Path | None,
    exec_fn: ExecFn,
) -> list[str]:
    configured = os.environ.get("AGENT_OPS_NIGHTLY_REVIEW_DIR")
    review_dir = (
        Path(configured).expanduser()
        if configured
        else paths.state_dir().parent / "knowledge-review/nightly"
    )
    return [
        *scan_events(events_path or paths.events_file(), cutoff),
        *scan_ledgers(moment, cutoff),
        *scan_herdr_agents(exec_fn),
        *interactive.scan_unfinished_handoffs(paths.state_dir()),
        *scan_conflicts(paths.state_dir()),
        *scan_systemd_failed(exec_fn),
        *scan_nightly_review(nightly_dir or review_dir),
    ]


def _handoff_findings(
    moment: float,
    target: divisions.Division | None,
    loaded: dict[str, divisions.Division],
    by_div: dict[str, list[str]],
) -> list[str]:
    stalled: dict[str, list[str]] = {}
    for div, line in wake.stuck_handoff_findings(paths.state_dir(), now=moment):
        stalled.setdefault(div, []).append(line)
        by_div.setdefault(div, []).append(line)
    if target is not None:
        return garden_report.scoped_findings(target, stalled, loaded)
    return [line for lines in stalled.values() for line in lines]


def run_garden(
    opts: GardenOptions | None = None,
    *,
    now: float | None = None,
    events_path: Path | None = None,
    nightly_dir: Path | None = None,
    exec_fn: ExecFn = default_exec,
) -> GardenDigest:
    """Execute one read-only gardening sweep and write its Markdown digest."""
    cfg = GardenOptions() if opts is None else opts
    moment = time.time() if now is None else now
    cutoff = garden_report.cutoff_time(cfg.since, moment)
    loaded = divisions.load_divisions()
    target_div, target_repos = garden_report.scope_repos(
        cfg.division, loaded, cfg.repos, default_repos(moment)
    )
    open_briefs = briefs.list_briefs(
        target_div.name if target_div else None, divisions=loaded
    )
    repo_found, by_div = garden_report.scan_grouped(
        target_repos, loaded, lambda r: scan_repo(r, exec_fn)
    )
    handoff_found = _handoff_findings(moment, target_div, loaded, by_div)
    host_found = (
        []
        if target_div is not None
        else _host_findings(moment, cutoff, events_path, nightly_dir, exec_fn)
    )
    scan_adhoc, adhoc_repos = garden_report.adhoc_targets(target_div, target_repos)
    adhoc_found = adhoc.scan_adhoc(cutoff, adhoc_repos) if scan_adhoc else []
    usage_report = token_usage.usage_for_garden(
        token_usage.GardenUsageScope(
            cfg.since, target_div, cfg.repos, loaded, cfg.cache_hit_threshold, moment
        )
    )
    usage_found = token_usage.collect_outlier_findings(usage_report, by_div)
    system_findings = [
        *host_found,
        *handoff_found,
        *repo_found,
        *adhoc_found,
        *usage_found,
    ]
    findings = [
        garden_report.brief_line(item) for item in open_briefs
    ] + system_findings
    day = datetime.fromtimestamp(moment, tz=UTC).strftime("%Y-%m-%d")
    default_out = (
        paths.state_dir() / "garden" / "divisions" / f"{target_div.name}.md"
        if target_div is not None
        else paths.state_dir() / "garden" / f"{day}.md"
    )
    report_path = cfg.output or default_out
    markdown = token_usage.append_markdown(
        garden_report.render_markdown(
            day, cfg.since, open_briefs, system_findings, loaded
        ),
        usage_report,
    )
    atomic_write(report_path, markdown)
    if cfg.output is None and target_div is None:
        atomic_write(paths.state_dir() / "garden" / "latest.md", markdown)
        if loaded:
            garden_report.write_digests(day, cfg.since, open_briefs, by_div, loaded)
            token_usage.append_division_digests(loaded, usage_report)

    notified = False
    if cfg.notify and findings:
        alert = (
            f"Garden digest ({len(findings)} items) at {report_path} — "
            "run triage-alerts (read-only) to prepare the Morning Brief: "
            + "; ".join(findings[:3])
        )
        notified = notify_oversee(alert, exec_fn, wake=cfg.wake)
    return GardenDigest(tuple(findings), report_path, markdown, notified, usage_report)


def cmd_garden_args(args: argparse.Namespace) -> int:
    """Build ``GardenOptions`` from parsed CLI args and run ``cmd_garden``."""
    raw_t: object = getattr(args, "cache_hit_threshold", None)
    threshold = float(raw_t) if isinstance(raw_t, (int, float)) else None
    opts = replace(garden_report.options_from_args(args), cache_hit_threshold=threshold)
    return cmd_garden(opts, json_out=bool(getattr(args, "json_out", False)))


def cmd_garden(opts: GardenOptions, *, json_out: bool = False) -> int:
    """CLI entry point for ``agent-ops garden``."""
    try:
        res = run_garden(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    if json_out:
        payload = {
            "since": opts.since,
            "division": opts.division,
            "report_path": str(res.report_path),
            "notified": res.notified,
            "findings": list(res.findings),
            "usage": token_usage.report_to_dict(res.usage)
            if res.usage is not None
            else None,
        }
        _ = sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0
    _ = sys.stdout.write(
        f"garden: {len(res.findings)} finding(s) written to {res.report_path}"
        + (" (notified oversee)" if res.notified else "")
        + "\n"
    )
    if line := token_usage.garden_summary_line(res.usage):
        _ = sys.stdout.write(f"  {line}")
    for item in res.findings:
        _ = sys.stdout.write(f"  - {item}\n")
    return 0
