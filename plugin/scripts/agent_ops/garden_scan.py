"""Finding collection for ``agent_ops.garden``."""

from __future__ import annotations

import collections
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    adhoc,
    authority,
    briefs,
    build_monitor,
    dispatch_worktree_store,
    division_pause,
    divisions,
    divisions_match,
    garden_archive,
    garden_comms,
    garden_determinism,
    garden_escalation_evidence,
    garden_loop_health,
    garden_outcomes,
    garden_report,
    garden_usage_signals,
    garden_usage_signals_io,
    garden_usage_signals_render,
    guards,
    paths,
    token_usage,
)
from agent_ops.garden_repos import RepoScan as RepoScan
from agent_ops.garden_repos import default_exec as default_exec
from agent_ops.garden_repos import scan_repo as scan_repo

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.garden_host import ExecFn

from agent_ops.garden_ledger_scan import jsonl_objects as _jsonl_objects
from agent_ops.garden_ledger_scan import recent_runs as recent_runs
from agent_ops.garden_ledger_scan import scan_ledgers as scan_ledgers

_ALERT_KINDS = frozenset(
    {"tick-spawn-failed", "hook-error", "config-error", "merge-interrupted"}
) | {"handoff-ack-refused"}


def scan_events(events_path: Path, cutoff: float) -> list[str]:
    """Count alert-worthy event kinds in ``events_path`` since ``cutoff``."""
    counts: collections.Counter[str] = collections.Counter()
    for obj in _jsonl_objects(events_path):
        ts = obj.get("ts")
        if isinstance(ts, (int, float)) and float(ts) < cutoff:
            continue
        kind = obj.get("kind")
        if kind == authority.WOULD_REFUSE:
            counts[f"{kind} [{obj.get('division')}] needs {obj.get('needed')}"] += 1
        elif isinstance(kind, str) and kind in _ALERT_KINDS:
            counts[kind] += 1
    lines = [f"events: {kind} x{count}" for kind, count in counts.most_common()]
    return lines + guards.garden_lines(_jsonl_objects(events_path), cutoff)


def _host_findings(
    scope: GardenScope, exec_fn: ExecFn, *, clear_transients: bool
) -> list[str]:
    return [
        *scan_events(scope.events_path or paths.events_file(), scope.cutoff),
        *scan_ledgers(scope.now, scope.cutoff),
        *garden_comms.scan_host(scope, exec_fn, clear_transients=clear_transients),
    ]


class GardenScope(NamedTuple):
    day: str
    now: float
    cutoff: float
    loaded: dict[str, divisions.Division]
    target: divisions.Division | None
    repos: tuple[Path, ...]
    allowed: frozenset[str] | None
    events_path: Path | None = None
    nightly_dir: Path | None = None


class GardenFindings(NamedTuple):
    findings: tuple[str, ...]
    by_div: dict[str, list[str]]
    open_briefs: list[briefs.Brief]
    usage: token_usage.UsageReport
    determinism: garden_determinism.DeterminismReport
    markdown: str
    loop_health: garden_loop_health.LoopHealthReport | None = None
    usage_signals: garden_usage_signals.Report | None = None
    unpushed: tuple[tuple[str, str | None], ...] = ()  # Repository and its row.


class PriorFindings(NamedTuple):
    repos: Sequence[str] = ()
    by_div: Mapping[str, Sequence[str]] | None = None
    stale_upkeep: Sequence[str] = ()


class Notices:
    """Which recipient has been told about which unpushed repository."""

    def __init__(self, unpushed: Mapping[str, str | None]) -> None:
        self._path: Path = paths.state_dir() / "garden" / "unpushed-told"
        self._keys: dict[str, str] = {row: key for key, row in unpushed.items() if row}
        text = self._path.read_text(encoding="utf-8") if self._path.exists() else ""
        clean = {key for key, row in unpushed.items() if row is None}
        pairs = (line.partition("\t") for line in text.splitlines())
        self._told: set[tuple[str, str]] = {
            (who, key) for who, _, key in pairs if key not in clean
        }
        self._save()

    def untold(self, who: str, lines: Sequence[str]) -> list[str]:
        """The lines, without the unpushed rows ``who`` has already had."""
        return [
            line
            for line in lines
            if line not in self._keys or (who, self._keys[line]) not in self._told
        ]

    def record(self, who: str, lines: Sequence[str]) -> None:
        """Remember that ``who`` has had these lines."""
        self._told.update(
            (who, self._keys[line]) for line in lines if line in self._keys
        )
        self._save()

    def _save(self) -> None:
        text = "".join(f"{who}\t{key}\n" for who, key in sorted(self._told))
        divisions.atomic_write(self._path, text)


def _archive_rows(
    repos: Mapping[Path, str],
    grouped: dict[str, list[str]],
    unpushed: dict[str, str | None],
) -> list[str]:
    try:
        excluded = garden_report.recurrence_exclusions()
    except (OSError, ValueError):
        excluded = set[Path]()  # The repair scan reports the bad setting.
    return garden_archive.inventory(
        repos,
        grouped,
        unpushed,
        lambda repo: repo in excluded or garden_report.is_upstream(repo),
    )


def _inventory(
    scope: GardenScope,
    grouped: dict[str, list[str]],
    cfg: garden_report.GardenOptions,
    unpushed: dict[str, str | None],
) -> list[str]:
    loaded = scope.loaded
    inventory: list[str] = []
    if cfg.archive_scan:
        paused = division_pause.paused()
        repos: dict[Path, str] = {}
        for repo in scope.repos:
            owner = divisions_match.resolve_division(repo, loaded).name
            if owner not in paused and (
                scope.allowed is None or owner in scope.allowed
            ):
                repos[repo] = owner
        inventory = _archive_rows(repos, grouped, unpushed)
    for worktree, line in build_monitor.stalls(
        paths.state_dir(), dispatch_worktree_store.build_lifecycles()
    ):
        owner = divisions_match.resolve_division(worktree, loaded).name
        if scope.allowed is None or owner in scope.allowed:
            grouped.setdefault(owner, []).append(line)
            inventory.append(line)
    return inventory


def collect_findings(
    cfg: garden_report.GardenOptions,
    scope: GardenScope,
    exec_fn: ExecFn,
    *,
    prior: PriorFindings | None = None,
) -> GardenFindings:
    """Read Garden state and render a digest, incorporating prior pass results."""
    loaded, target, moment, cutoff = scope.loaded, scope.target, scope.now, scope.cutoff
    prior = prior or PriorFindings()
    grouped = {name: list(lines) for name, lines in (prior.by_div or {}).items()}
    evidence = briefs.work_evidence()
    records = briefs.list_briefs(
        target.name if target else None, divisions=loaded, include_resolved=True
    )
    open_briefs = [item for item in records if evidence.classify(item) == "open"]
    handoffs = garden_comms.scan_handoffs(scope, grouped, exec_fn)
    host = (
        []
        if target
        else _host_findings(scope, exec_fn, clear_transients=not cfg.dry_run)
    )
    scan_adhoc, adhoc_repos = garden_report.adhoc_targets(target, scope.repos)
    adhoc_found = adhoc.scan_adhoc(cutoff, adhoc_repos) if scan_adhoc else []
    usage = token_usage.usage_for_garden(
        token_usage.GardenUsageScope(
            cfg.since,
            target,
            cfg.repos,
            loaded,
            cfg.cache_hit_threshold,
            moment,
            preview_repos=cfg.repos if cfg.dry_run else None,
        )
    )
    signals = garden_usage_signals_io.collect(
        usage.sessions,
        garden_usage_signals.Window(cutoff, moment),
        config_path=paths.config_file(),
    ).scoped(scope.allowed)
    determinism = garden_determinism.audit_sessions(usage.sessions, cutoff=cutoff)
    loop_health = garden_loop_health.scan_loop_health(
        scope.repos, state_dir=paths.state_dir(), now=moment
    )
    recurring, coverage = garden_escalation_evidence.collect_recurrence(
        scope,
        exec_fn,
        grouped,
        explicit=bool(cfg.repos),
        native=garden_loop_health.native_turns(usage.sessions, _codex_lines),
    )
    unpushed: dict[str, str | None] = {}
    inventory = _inventory(scope, grouped, cfg, unpushed)
    system = [
        *inventory,
        *host,
        *handoffs,
        *prior.repos,
        *adhoc_found,
        *token_usage.collect_outlier_findings(usage, grouped),
        *garden_determinism.collect_findings(determinism, grouped),
        *signals.collect_findings(grouped),
        *loop_health.finding_lines(),
        *prior.stale_upkeep,
        *recurring,
    ]
    actionable = garden_report.actionable_briefs(open_briefs).items
    window_briefs = [
        b
        for b in records
        if b.resolved is None or b.resolved >= cutoff or b.id in evidence.protected
    ]
    markdown = garden_report.render_markdown(
        scope.day, cfg.since, window_briefs, system, loaded
    )
    markdown = garden_determinism.append_markdown(
        token_usage.append_markdown(markdown, usage), determinism
    )
    outcomes = garden_outcomes.OutcomeScope(
        scope.repos, paths.state_dir(), cutoff, moment, scope.allowed
    )
    markdown = garden_outcomes.append_markdown(markdown, outcomes, exec_fn)
    if section := loop_health.markdown_section():
        markdown = f"{markdown.rstrip()}\n\n{section}"
    markdown = garden_escalation_evidence.append_coverage(markdown, coverage)
    from agent_ops import garden_plan_reports

    markdown += garden_plan_reports.section(scope.now, scope.repos, scope.allowed)
    return GardenFindings(
        (*map(garden_report.brief_line, actionable), *system),
        grouped,
        open_briefs,
        usage,
        determinism,
        garden_usage_signals_render.append_markdown(markdown, signals),
        loop_health,
        signals,
        tuple(unpushed.items()),
    )


def _codex_lines(transcript: str) -> list[str]:
    target = garden_determinism.resolve_activity_path(transcript, "codex")
    return garden_determinism.read_bounded_lines(target)
