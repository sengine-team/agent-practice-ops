"""Trace, Sprawl, docs, division briefs, and nightly-review digest."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    adhoc,
    briefs,
    cleanup,
    divisions,
    garden_comms,
    garden_determinism,
    garden_host,
    garden_outcomes,
    garden_providers,
    garden_prune,
    garden_report,
    garden_repos,
    interactive,
    paths,
    token_usage,
    wake,
)
from agent_ops.dispatch_worktree import scan_conflicts
from agent_ops.garden_cli import cmd_garden_args as cmd_garden_args
from agent_ops.garden_cli import configure_parser as configure_parser
from agent_ops.garden_report import GardenOptions as GardenOptions
from agent_ops.garden_scan import (
    default_exec,
    recent_runs,
    scan_events,
    scan_ledgers,
    scan_repo,
)
from agent_ops.projects_root import projects_root
from agent_ops.runs import atomic_write

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_ops.commands import CommandResult


@dataclass(frozen=True)
class GardenDigest:
    """Aggregated findings and rendered Markdown report for one garden run."""

    findings: tuple[str, ...]
    report_path: Path
    markdown: str
    notified: bool = False
    usage: token_usage.UsageReport | None = None
    upkeep: garden_prune.PruneSummary | None = None
    cleanup: cleanup.CleanupResult | None = None
    determinism: garden_determinism.DeterminismReport | None = None


def default_repos(now: float) -> tuple[Path, ...]:
    """Return ``agent-practice-*`` repos plus all repos with runs in the last 7d."""
    base = projects_root()
    candidates = list(base.glob("agent-practice-*")) if base.is_dir() else []
    for run in recent_runs(now):
        candidates.extend(map(Path, run.repos))
        if run.units_repo:
            candidates.append(Path(run.units_repo))
    return tuple(sorted({p for p in candidates if (p / ".git").exists()}))


def scan_nightly_review(review_dir: Path) -> list[str]:
    """Return a finding if the latest nightly knowledge review flagged CHECK/REVERT."""
    if not review_dir.is_dir():
        return []
    reports = sorted(set(review_dir.glob("*.md")) - set(review_dir.glob("*.prompt.md")))
    if not reports:
        return []
    latest = reports[-1]
    line = next(iter(latest.read_text(encoding="utf-8").splitlines()), "").strip()
    if "CHECK" in line or "REVERT" in line:
        return [f"knowledge-nightly-review ({latest.name}): {line}"]
    return []


def _host_findings(
    moment: float,
    cutoff: float,
    loaded: dict[str, divisions.Division],
    overrides: tuple[Path | None, Path | None],
    exec_fn: garden_host.ExecFn,
) -> list[str]:
    configured = os.environ.get("AGENT_OPS_NIGHTLY_REVIEW_DIR")
    fallback = paths.state_dir().parent / "knowledge-review/nightly"
    review_dir = Path(configured).expanduser() if configured else fallback

    def herdr(args: Sequence[str]) -> CommandResult:
        return exec_fn(["herdr", *args], None)

    return [
        *scan_events(overrides[0] or paths.events_file(), cutoff),
        *scan_ledgers(moment, cutoff),
        *garden_host.scan_herdr_agents(exec_fn),
        *garden_host.scan_herdr_panes(exec_fn),
        *garden_comms.scan_comms(paths.state_dir(), loaded, now=moment, herdr=herdr),
        *garden_providers.scan_providers(exec_fn),
        *interactive.scan_unfinished_handoffs(paths.state_dir()),
        *scan_conflicts(paths.state_dir()),
        *garden_host.scan_systemd_failed(exec_fn),
        *scan_nightly_review(overrides[1] or review_dir),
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
    return list(chain.from_iterable(stalled.values()))


def run_garden(
    opts: GardenOptions | None = None,
    *,
    now: float | None = None,
    events_path: Path | None = None,
    nightly_dir: Path | None = None,
    exec_fn: garden_host.ExecFn = default_exec,
) -> GardenDigest:
    """Execute one deterministic gardening sweep, upkeep pass, and Markdown digest."""
    cfg = GardenOptions() if opts is None else opts
    moment = time.time() if now is None else now
    cutoff = garden_report.cutoff_time(cfg.since, moment)
    loaded = divisions.load_divisions()
    target_div, target_repos = garden_report.scope_repos(
        cfg.division, loaded, cfg.repos, default_repos(moment)
    )
    allowed = garden_report.division_scope(target_div, loaded)
    repo_found, by_div = garden_repos.scan_repos(
        target_repos,
        loaded,
        lambda r: scan_repo(r, exec_fn, now=moment),
        garden_repos.IntakePolicy(moment, allowed, cfg.dry_run),
    )
    upkeep, stale_upkeep = garden_prune.run_for_garden(
        paths.state_dir(),
        now=moment,
        policy=garden_prune.PrunePolicy(
            cfg.retention_days, dry_run=cfg.dry_run, enabled=cfg.prune
        ),
        allowed_divisions=allowed,
        by_div=by_div,
    )
    cleaned = cleanup.run_for_pass(
        apply=cfg.apply,
        dry_run=cfg.dry_run,
        host_sessions=cfg.host_sessions,
        state_dir=paths.state_dir(),
    )
    open_briefs = briefs.list_briefs(
        target_div.name if target_div else None, divisions=loaded
    )
    handoff_found = _handoff_findings(moment, target_div, loaded, by_div)
    host_found = (
        []
        if target_div is not None
        else _host_findings(moment, cutoff, loaded, (events_path, nightly_dir), exec_fn)
    )
    scan_adhoc, adhoc_repos = garden_report.adhoc_targets(target_div, target_repos)
    adhoc_found = adhoc.scan_adhoc(cutoff, adhoc_repos) if scan_adhoc else []
    usage_report = token_usage.usage_for_garden(
        token_usage.GardenUsageScope(
            cfg.since, target_div, cfg.repos, loaded, cfg.cache_hit_threshold, moment
        )
    )
    usage_found = token_usage.collect_outlier_findings(usage_report, by_div)
    determinism_report = garden_determinism.audit_sessions(
        usage_report.sessions, cutoff=cutoff
    )
    determinism_found = garden_determinism.collect_findings(determinism_report, by_div)
    system_findings = [
        *host_found,
        *handoff_found,
        *repo_found,
        *adhoc_found,
        *usage_found,
        *determinism_found,
        *stale_upkeep,
    ]
    actionable = garden_report.actionable_briefs(open_briefs).items
    findings = [*map(garden_report.brief_line, actionable), *system_findings]
    day = datetime.fromtimestamp(moment, tz=UTC).strftime("%Y-%m-%d")
    default_out = (
        paths.state_dir() / "garden" / "divisions" / f"{target_div.name}.md"
        if target_div is not None
        else paths.state_dir() / "garden" / f"{day}.md"
    )
    report_path = cfg.output or default_out
    md = token_usage.append_markdown(
        garden_report.render_markdown(
            day, cfg.since, open_briefs, system_findings, loaded
        ),
        usage_report,
    )
    md = garden_determinism.append_markdown(md, determinism_report)
    outcome_scope = garden_outcomes.OutcomeScope(
        target_repos, paths.state_dir(), cutoff, moment, allowed
    )
    md = garden_outcomes.append_markdown(md, outcome_scope, exec_fn)
    markdown = cleanup.append_markdown(
        garden_prune.append_markdown(md, upkeep), cleaned
    )
    if not cfg.dry_run:
        bundle = (
            day,
            target_div,
            open_briefs,
            by_div,
            loaded,
            usage_report,
            determinism_report,
        )
        _persist_digests(cfg, report_path, markdown, bundle)
    notified = (
        _notify_garden(
            cfg,
            report_path,
            findings,
            (day, moment, target_div, by_div, loaded),
            exec_fn,
        )
        if cfg.notify and not cfg.dry_run
        else False
    )
    return GardenDigest(
        tuple(findings),
        report_path,
        markdown,
        notified,
        usage_report,
        upkeep,
        cleaned,
        determinism_report,
    )


_BRIEF_PREFIXES = ("brief [", "stale brief [")


def _notify_division(
    div: divisions.Division,
    items: list[str],
    day: str,
    moment: float,
    report: Path,
) -> bool:
    sig = "\n".join(sorted(set(items)))
    key = f"garden-div:{div.name}:{day}:{sha256(sig.encode()).hexdigest()[:12]}"
    body = f"Garden digest ({len(items)} new finding(s)) at {report}: {'; '.join(items[:3])}"
    if wake.has_notice(div.name, body, key):
        return False
    opts = wake.WakeOptions(key=key, now=moment, pointer=True)
    res = wake.wake_agent(divisions.agent_name(div), body, division=div.name, opts=opts)
    return res.outcome == "queued"


def _notify_garden(
    cfg: GardenOptions,
    report_path: Path,
    findings: list[str],
    ctx: tuple[
        str,
        float,
        divisions.Division | None,
        dict[str, list[str]],
        dict[str, divisions.Division],
    ],
    exec_fn: garden_host.ExecFn,
) -> bool:
    day, moment, target_div, by_div, loaded = ctx
    notified = False
    if findings:
        alert = (
            f"Garden digest ({len(findings)} items) at {report_path} — "
            "run triage-alerts (read-only) to prepare the Morning Brief: "
            + "; ".join(findings[:3])
        )
        notified = garden_host.notify_oversee(alert, exec_fn, wake=cfg.wake)
    if not loaded or (cfg.output is not None and target_div is None):
        return notified
    held = wake.paused_divisions()
    targets = [target_div] if target_div is not None else list(loaded.values())
    for div in targets:
        if div.name in held:
            continue
        raw = (
            garden_report.scoped_findings(div, by_div, loaded)
            if target_div is not None
            else by_div.get(div.name, [])
        )
        items = [ln for ln in raw if not ln.startswith(_BRIEF_PREFIXES)]
        div_report = (
            report_path
            if target_div is not None
            else paths.state_dir() / "garden" / "divisions" / f"{div.name}.md"
        )
        if items and _notify_division(div, items, day, moment, div_report):
            notified = True
    return notified


def _persist_digests(
    cfg: GardenOptions,
    report_path: Path,
    markdown: str,
    bundle: tuple[
        str,
        divisions.Division | None,
        list[briefs.Brief],
        dict[str, list[str]],
        dict[str, divisions.Division],
        token_usage.UsageReport,
        garden_determinism.DeterminismReport,
    ],
) -> None:
    day, target_div, open_briefs, by_div, loaded, usage_report, determinism_report = (
        bundle
    )
    atomic_write(report_path, markdown)
    if cfg.output is None and target_div is None:
        atomic_write(paths.state_dir() / "garden" / "latest.md", markdown)
        if loaded:
            garden_report.write_digests(day, cfg.since, open_briefs, by_div, loaded)
            token_usage.append_division_digests(loaded, usage_report)
            garden_determinism.append_division_digests(
                paths.state_dir() / "garden" / "divisions",
                loaded,
                lambda name: garden_report.division_scope(loaded[name], loaded),
                determinism_report,
                atomic_write,
            )
