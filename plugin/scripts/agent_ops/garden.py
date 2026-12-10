"""Read-only trace, Sprawl, docs, division briefs, and nightly-review digest."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import adhoc, briefs, divisions, garden_report, interactive, paths, wake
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
    default_repos,
    scan_events,
    scan_ledgers,
    scan_nightly_review,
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


def configure_parser(cmd: argparse.ArgumentParser) -> None:
    """Register ``agent-ops garden`` flags on ``cmd``."""
    garden_report.configure_garden_parser(cmd)


def _host_findings(
    moment: float,
    cutoff: float,
    events_path: Path | None,
    nightly_dir: Path | None,
    exec_fn: ExecFn,
) -> list[str]:
    review_dir = (
        nightly_dir
        if nightly_dir is not None
        else Path.home() / ".local/state/knowledge-review/nightly"
    )
    return [
        *scan_events(events_path or paths.events_file(), cutoff),
        *scan_ledgers(moment, cutoff),
        *scan_herdr_agents(exec_fn),
        *interactive.scan_unfinished_handoffs(paths.state_dir()),
        *scan_conflicts(paths.state_dir()),
        *scan_systemd_failed(exec_fn),
        *scan_nightly_review(review_dir),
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
    system_findings = [
        *host_found,
        *handoff_found,
        *repo_found,
        *adhoc_found,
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
    markdown = garden_report.render_markdown(
        day, cfg.since, open_briefs, system_findings, loaded
    )
    atomic_write(report_path, markdown)
    if cfg.output is None and target_div is None:
        atomic_write(paths.state_dir() / "garden" / "latest.md", markdown)
        if loaded:
            garden_report.write_digests(day, cfg.since, open_briefs, by_div, loaded)

    notified = False
    if cfg.notify and findings:
        alert = (
            f"Garden digest ({len(findings)} items) at {report_path} — "
            "run triage-alerts (read-only) to prepare the Morning Brief: "
            + "; ".join(findings[:3])
        )
        notified = notify_oversee(alert, exec_fn, wake=cfg.wake)
    return GardenDigest(tuple(findings), report_path, markdown, notified)


def cmd_garden_args(args: argparse.Namespace) -> int:
    """Build ``GardenOptions`` from parsed CLI args and run ``cmd_garden``."""
    return cmd_garden(garden_report.options_from_args(args))


def cmd_garden(opts: GardenOptions) -> int:
    """CLI entry point for ``agent-ops garden``."""
    try:
        res = run_garden(opts)
    except ValueError as exc:
        _ = sys.stderr.write(f"agent-ops: {exc}\n")
        return 2
    _ = sys.stdout.write(
        f"garden: {len(res.findings)} finding(s) written to {res.report_path}"
        + (" (notified oversee)" if res.notified else "")
        + "\n"
    )
    for item in res.findings:
        _ = sys.stdout.write(f"  - {item}\n")
    return 0
