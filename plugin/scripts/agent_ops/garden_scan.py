"""Finding collection for ``agent_ops.garden``."""

from __future__ import annotations

import collections
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from agent_ops import (
    adhoc,
    authority,
    briefs,
    divisions,
    garden_closed,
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
    runs,
    token_usage,
)
from agent_ops.commands import make_runner
from agent_ops.garden_repos import RepoScan as RepoScan
from agent_ops.garden_repos import default_exec as default_exec
from agent_ops.garden_repos import scan_repo as scan_repo
from agent_ops.jsontypes import loads_object

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from agent_ops.garden_host import ExecFn
    from agent_ops.jsontypes import JsonObject

_ALERT_KINDS = frozenset(
    {"tick-spawn-failed", "hook-error", "config-error", "merge-interrupted"}
) | {"handoff-ack-refused"}
_LEDGER_KINDS = frozenset({"stall", "blocked", "merge-failed", "collision"})
_LEDGER_RECOVERY = frozenset(
    {"claim", "takeover", "release", "progress", "unblock", "merged"}
)
_LIVE_STATUSES = frozenset({"running", "paused", "draining", "wrapping-up"})
_RECENT_REPO_WINDOW_S = 7 * 86400.0
_COMMON_DIR = ("rev-parse", "--path-format=absolute", "--git-common-dir")


def _jsonl_objects(path: Path) -> Iterator[JsonObject]:
    if path.is_file():
        yield from filter(
            None, map(loads_object, path.read_text(encoding="utf-8").splitlines())
        )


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


def recent_runs(now: float) -> list[runs.Run]:
    cutoff = now - _RECENT_REPO_WINDOW_S
    return [
        r for r in runs.all_runs() if r.status in _LIVE_STATUSES or r.created >= cutoff
    ]


def _ledger_subject(entry: JsonObject, kind: str) -> tuple[str, ...]:
    if kind == "collision":
        return ("collision", str(entry.get("branch")), str(entry.get("other")))
    for field in ("unit", "session"):
        value = entry.get(field)
        if isinstance(value, str):
            return (field, value)
    return ()


def _ledger_counts(path: Path, now: float, cutoff: float) -> collections.Counter[str]:
    counts: collections.Counter[str] = collections.Counter()
    active: dict[tuple[str, ...], set[str]] = {}
    for entry in _jsonl_objects(path):
        stamp, kind = entry.get("time"), entry.get("kind")
        if (
            isinstance(stamp, bool)
            or not isinstance(stamp, (int, float))
            or not -inf < stamp <= now
            or not isinstance(kind, str)
        ):
            continue
        kind = "blocked" if kind == "block" else kind
        subject = _ledger_subject(entry, kind)
        if kind in _LEDGER_RECOVERY or (
            kind == "collision" and entry.get("paths") == []
        ):
            _ = active.pop(subject, None)
        elif kind in _LEDGER_KINDS:
            incidents = active.setdefault(subject, set())
            if kind not in incidents and stamp >= cutoff:
                counts[kind] += 1
            incidents.add(kind)
    return counts


def scan_ledgers(now: float, cutoff: float) -> list[str]:
    """Summarize incident transitions in recent runs' shared Git ledgers."""
    items: list[str] = []
    git = make_runner("git", seconds=45.0)
    for run in recent_runs(now):
        if not run.units_repo:
            continue
        result = git(["-C", run.units_repo, *_COMMON_DIR])
        common = result.stdout.strip()
        if result.returncode != 0 or not common:
            continue
        ledger = Path(common) / "agent-ops" / run.id / "ledger.jsonl"
        counts = _ledger_counts(ledger, now, cutoff)
        if counts:
            summary = ", ".join(f"{k} x{v}" for k, v in counts.most_common())
            items.append(f"ledger ({run.title or run.id}): {summary}")
    return items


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


class PriorFindings(NamedTuple):
    repos: Sequence[str] = ()
    by_div: Mapping[str, Sequence[str]] | None = None
    stale_upkeep: Sequence[str] = ()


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
    open_briefs = briefs.list_briefs(target.name if target else None, divisions=loaded)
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
            cfg.since, target, cfg.repos, loaded, cfg.cache_hit_threshold, moment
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
    system = [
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
    window_briefs = garden_closed.with_closed(open_briefs, target, cutoff, loaded)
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
    return GardenFindings(
        (*map(garden_report.brief_line, actionable), *system),
        grouped,
        open_briefs,
        usage,
        determinism,
        garden_usage_signals_render.append_markdown(markdown, signals),
        loop_health,
        signals,
    )


def _codex_lines(transcript: str) -> list[str]:
    target = garden_determinism.resolve_activity_path(transcript, "codex")
    return garden_determinism.read_bounded_lines(target)
