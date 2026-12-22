"""Trace, Sprawl, docs, division briefs, and nightly-review digest."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    brief_proposals,
    cleanup,
    divisions,
    garden_closed,
    garden_determinism,
    garden_escalation_evidence,
    garden_host,
    garden_loop_health,
    garden_proposals,
    garden_prune,
    garden_report,
    garden_repos,
    garden_sprawl_intake,
    garden_usage_signals_render,
    paths,
    token_usage,
    wake,
)
from agent_ops.garden_cli import cmd_garden_args as cmd_garden_args
from agent_ops.garden_cli import configure_parser as configure_parser
from agent_ops.garden_comms import scan_nightly_review as scan_nightly_review
from agent_ops.garden_obsolete import Notices
from agent_ops.garden_report import GardenOptions as GardenOptions
from agent_ops.garden_repos import default_exec as default_exec
from agent_ops.garden_scan import (
    GardenScope,
    PriorFindings,
    collect_findings,
    recent_runs,
)
from agent_ops.projects_root import main_checkout, projects_root
from agent_ops.runs import atomic_write

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_ops import garden_sprawl
    from agent_ops.garden_scan import GardenFindings
    from agent_ops.garden_usage_signals import Report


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
    loop_health: garden_loop_health.LoopHealthReport | None = None
    usage_signals: Report | None = None


def default_repos(now: float) -> tuple[Path, ...]:
    """Return ``agent-practice-*`` repos plus all repos with runs in the last 7d.

    A recent run may record a linked worktree; scan its verified main checkout
    instead, so retained dispatch worktrees do not report their own stale docs.
    """
    base = projects_root()
    candidates = list(base.glob("agent-practice-*")) if base.is_dir() else []
    run_paths: list[Path] = []
    for run in recent_runs(now):
        run_paths.extend(map(Path, run.repos))
        if run.units_repo:
            run_paths.append(Path(run.units_repo))
    candidates.extend(
        (main_checkout(p) if (p / ".git").is_file() else None) or p for p in run_paths
    )
    return tuple(sorted({p for p in candidates if (p / ".git").exists()}))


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
    now = time.time() if now is None else now
    cutoff = garden_report.cutoff_time(cfg.since, now)
    loaded = divisions.load_divisions()
    target, repos = garden_report.scope_repos(
        cfg.division, loaded, cfg.repos, default_repos(now)
    )
    allowed = garden_report.division_scope(target, loaded)
    day = datetime.fromtimestamp(now, tz=UTC).strftime("%Y-%m-%d")
    scope = GardenScope(
        day, now, cutoff, loaded, target, repos, allowed, events_path, nightly_dir
    )
    repo_found, by_div = _apply_intake(
        garden_repos.collect_repos(scope, exec_fn), now=now, dry_run=cfg.dry_run
    )
    upkeep, stale_upkeep = garden_prune.run_for_garden(
        paths.state_dir(),
        now=now,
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
    prior = PriorFindings(repo_found, by_div, stale_upkeep)
    collected = collect_findings(cfg, scope, exec_fn, prior=prior)
    filename = f"divisions/{target.name}.md" if target else f"{day}.md"
    report_path = cfg.output or paths.state_dir() / "garden" / filename
    markdown = cleanup.append_markdown(
        garden_prune.append_markdown(collected.markdown, upkeep), cleaned
    )
    today = date.fromisoformat(scope.day)
    scans = garden_report.scan_grouped(
        scope.repos,
        scope.loaded,
        lambda repo: garden_proposals.scan(repo, today, exec_fn),
    )
    output = report_path.with_name(report_path.name + ".proposed.md")
    digest = garden_proposals.digest(
        scans, scope.allowed, scope.day, output, brief_proposals.proposed_dispositions
    )
    markdown += digest.appendix(cfg.dry_run)
    if not cfg.dry_run:
        digest.publish(output, collected.by_div, atomic_write)
        _persist_digests(cfg, report_path, markdown, scope, collected)
    notified = (
        _notify_garden(cfg, report_path, scope, collected, exec_fn)
        if cfg.notify and not cfg.dry_run
        else False
    )
    return GardenDigest(
        collected.findings,
        report_path,
        markdown,
        notified,
        collected.usage,
        upkeep,
        cleaned,
        collected.determinism,
        collected.loop_health,
        collected.usage_signals,
    )


def _apply_intake(
    scans: Iterable[garden_repos.RepoFindings], *, now: float, dry_run: bool
) -> tuple[list[str], dict[str, list[str]]]:
    """Report candidates or queue authorized intake, preserving digest routing."""
    repo_found: list[str] = []
    by_div: dict[str, list[str]] = {}
    preview = dry_run or divisions.require_orchestrator(os.environ) is not None
    debts: list[tuple[str, garden_sprawl.RefactorHandoff]] = []
    intake: list[tuple[str, str]] = []
    for scanned in scans:
        repo_found.extend(scanned.findings)
        if scanned.findings:
            for owner in sorted(scanned.owners):
                by_div.setdefault(owner, []).extend(scanned.findings)
        if isinstance(scanned.debt, str):
            intake.append((scanned.intake_owner, scanned.debt))
        elif scanned.debt is not None:
            debts.append((scanned.intake_owner, scanned.debt))
    intake += garden_sprawl_intake.queue(debts, now=now, preview=preview)
    for owner, line in intake:
        repo_found.append(line)
        by_div.setdefault(owner, []).append(line)
    return repo_found, by_div


def _notify_division(
    div: divisions.Division,
    items: list[str],
    day: str,
    moment: float,
    report: Path,
) -> bool | None:
    """Queue the notice: False when that failed, None when it was queued before."""
    sig = "\n".join(sorted(set(items)))
    key = f"garden-div:{div.name}:{day}:{sha256(sig.encode()).hexdigest()[:12]}"
    body = f"Garden digest ({len(items)} new finding(s)) at {report}: {'; '.join(items[:3])}"
    if wake.has_notice(div.name, body, key):
        return None
    opts = wake.WakeOptions(key=key, now=moment, pointer=True)
    res = wake.wake_agent(divisions.agent_name(div), body, division=div.name, opts=opts)
    return res.outcome == "queued"


def _notify_garden(
    cfg: GardenOptions,
    report_path: Path,
    scope: GardenScope,
    collected: GardenFindings,
    exec_fn: garden_host.ExecFn,
) -> bool:
    notices = Notices(dict(collected.unpushed))
    daily = garden_escalation_evidence.daily_findings(collected.findings)
    findings = notices.untold("oversee", daily)
    notified = False
    if findings:
        alert = (
            f"Garden digest ({len(findings)} items) at {report_path} — "
            "run triage-alerts (read-only) to prepare the Morning Brief: "
            + "; ".join(findings[:3])
        )
        notified = garden_host.notify_oversee(alert, exec_fn, wake=cfg.wake)
        if notified:
            notices.record("oversee", findings)
    told = _notify_divisions(cfg, report_path, scope, collected.by_div, notices)
    return notified or told


def _notify_divisions(
    cfg: GardenOptions,
    report_path: Path,
    scope: GardenScope,
    by_div: dict[str, list[str]],
    notices: Notices,
) -> bool:
    target_div, loaded = scope.target, scope.loaded
    if not loaded or (cfg.output is not None and target_div is None):
        return False
    held = wake.paused_divisions()
    targets = [target_div] if target_div is not None else list(loaded.values())
    notified = False
    for div in targets:
        if div.name in held:
            continue
        raw = (
            garden_report.scoped_findings(div, by_div, loaded)
            if target_div is not None
            else by_div.get(div.name, [])
        )
        div_report = (
            report_path
            if target_div is not None
            else paths.state_dir() / "garden" / "divisions" / f"{div.name}.md"
        )
        if _tell_division(div, raw, scope=scope, report=div_report, notices=notices):
            notified = True
    return notified


def _tell_division(
    div: divisions.Division,
    raw: list[str],
    *,
    scope: GardenScope,
    report: Path,
    notices: Notices,
) -> bool:
    """Queue what ``div`` has not had yet, and remember it once queued."""
    notifiable = list(filter(garden_escalation_evidence.notifiable, raw))
    items = notices.untold(div.name, notifiable)
    if not items:
        return False
    sent = _notify_division(div, items, scope.day, scope.now, report)
    if sent is not False:
        notices.record(div.name, items)
    return sent is True


def _persist_digests(
    cfg: GardenOptions,
    report_path: Path,
    markdown: str,
    scope: GardenScope,
    collected: GardenFindings,
) -> None:
    loaded = scope.loaded
    atomic_write(report_path, markdown)
    if cfg.output is None and scope.target is None:
        atomic_write(paths.state_dir() / "garden" / "latest.md", markdown)
        if loaded:
            garden_report.write_digests(
                scope.day,
                cfg.since,
                garden_closed.with_closed(
                    collected.open_briefs, None, scope.cutoff, loaded
                ),
                collected.by_div,
                loaded,
            )
            token_usage.append_division_digests(loaded, collected.usage)
            garden_determinism.append_division_digests(
                paths.state_dir() / "garden" / "divisions",
                loaded,
                lambda name: garden_report.division_scope(loaded[name], loaded),
                collected.determinism,
                atomic_write,
            )
            if collected.usage_signals is not None:
                for div in loaded.values():
                    path = paths.state_dir() / "garden" / "divisions" / f"{div.name}.md"
                    report = collected.usage_signals.scoped(
                        garden_report.division_scope(div, loaded)
                    )
                    atomic_write(
                        path,
                        garden_usage_signals_render.append_markdown(
                            path.read_text(encoding="utf-8"), report
                        ),
                    )
