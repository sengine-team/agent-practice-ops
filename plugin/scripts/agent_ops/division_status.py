"""Deterministic all-division status report for General Staff (`oversee`) startup."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    build_monitor,
    dispatch_worktree_store,
    divisions,
    divisions_match,
    review_backpressure,
)
from agent_ops.commands import Runner, make_runner
from agent_ops.division_status_cache import DisplayCache
from agent_ops.division_status_cli import (
    add_report_flags as add_report_flags,
)
from agent_ops.division_status_cli import (
    collect_briefs,
    collect_handoffs,
    parse_garden_file,
    run_divisions_report_cli,
)
from agent_ops.division_status_collect import collect_herdr_state, collect_runs
from agent_ops.division_status_render import (
    AllDivisionsReport,
    DivisionSnapshot,
    extract_summary_line,
    render_markdown,
    summary_line,
)
from agent_ops.division_status_store import (
    snapshot_lists as snapshot_lists,
)

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping
    from pathlib import Path

DEFAULT_MAX_AGE_SECONDS = 3600.0


@dataclass(frozen=True)
class StatusOptions:
    """Options controlling deterministic status report generation and reuse."""

    max_age_s: float = DEFAULT_MAX_AGE_SECONDS
    force: bool = False
    now: float | None = None
    state_dir: Path | None = None
    output: Path | None = None


@dataclass(frozen=True)
class StatusReportResult:
    """Result of ensuring or generating the all-division status report."""

    path: Path
    generated: bool
    reason: str
    summary_line: str
    markdown: str
    report: AllDivisionsReport | None = None


def status_report_path(state_dir: Path | None = None) -> Path:
    """Return the canonical path for the all-division oversee status report."""
    root = divisions.state_path() if state_dir is None else state_dir
    return root / "status" / "all-divisions.md"


def _ordered_divisions(
    loaded: Mapping[str, divisions.Division],
) -> list[divisions.Division]:
    roots = [d for d in loaded.values() if not d.parent or d.parent not in loaded]
    seen: set[str] = set()
    ordered: list[divisions.Division] = []

    def visit(div: divisions.Division) -> None:
        if div.name in seen:
            return
        seen.add(div.name)
        ordered.append(div)
        for child in divisions_match.child_divisions(div.name, loaded):
            visit(child)

    for root in roots:
        visit(root)
    return ordered


def _leader_state(
    div: divisions.Division,
    herdr_ok: bool,
    live: Mapping[str, tuple[str, str, str]],
    ws_map: Mapping[str, str],
) -> str:
    if not herdr_ok:
        return "unavailable"
    hit = live.get(divisions.agent_name(div))
    if hit is not None:
        return f"live ({hit[0]}, {hit[1]}/{hit[2]})"
    ws_id = next(
        (
            ws_map[label]
            for label in divisions.leader_workspace_labels(div)
            if label in ws_map
        ),
        None,
    )
    return f"sleeping ({ws_id})" if ws_id else "stopped"


def build_status_report(
    *,
    now: float | None = None,
    state_dir: Path | None = None,
    runner: Runner | None = None,
    configured: Mapping[str, divisions.Division] | None = None,
) -> AllDivisionsReport:
    """Build a deterministic all-division status report without slow repo scans."""
    moment = time.time() if now is None else now
    root = divisions.state_path() if state_dir is None else state_dir
    loaded = divisions.load_divisions() if configured is None else configured
    herdr_ok, live, ws_map, live_runs = collect_herdr_state(
        make_runner("herdr") if runner is None else runner
    )
    active_runs, recent_runs, ungrouped = collect_runs(root, loaded, moment, live_runs)
    evidence = briefs.work_evidence(root)
    cache = DisplayCache(root)
    states, pending_ho = (
        collect_briefs(root, evidence, cache),
        collect_handoffs(root, cache),
    )
    cache.publish()
    latest_status, latest_findings, latest_bad = parse_garden_file(
        root / "garden" / "latest.md", moment
    )
    stale_notes = [f"Incomplete work evidence: {name}" for name in evidence.incomplete]
    if not herdr_ok:
        stale_notes.append("herdr: unavailable (leader states unknown)")
    if latest_bad:
        stale_notes.append(f"garden/latest.md: {latest_status}")
    pending = review_backpressure.review_snapshot(
        loaded.keys(), root, moment, live.keys()
    )
    caps = review_backpressure.load_config()
    stalls: dict[str, list[str]] = {}
    for worktree, line in build_monitor.stalls(
        root, dispatch_worktree_store.build_lifecycles(root)
    ):
        owner = divisions_match.resolve_division(worktree, loaded)
        if not owner.standalone:
            stalls.setdefault(owner.name, []).append(line)
    snaps: list[DivisionSnapshot] = []
    for div in _ordered_divisions(loaded):
        repos = divisions_match.division_repos(div, loaded)
        g_status, g_findings, g_bad = parse_garden_file(
            root / "garden" / "divisions" / f"{div.name}.md", moment
        )
        if g_bad:
            stale_notes.append(f"{div.name} garden digest: {g_status}")
        snaps.append(
            DivisionSnapshot(
                name=div.name,
                short=div.tag,
                workspace=divisions.workspace_label(div),
                parent=div.parent,
                repo_count=len(repos),
                leader_state=_leader_state(div, herdr_ok, live, ws_map),
                active_runs=tuple(active_runs.get(div.name, ())),
                recent_runs=tuple(recent_runs.get(div.name, ())[:3]),
                open_briefs=tuple(states["open"].get(div.name, ())),
                build_stall=" | ".join(sorted(stalls.get(div.name, []))),
                pending_review=pending[div.name],
                review_limit=caps.limit_for(div.name),
                review_briefs=tuple(states["review"].get(div.name, ())),
                linked_briefs=tuple(states["linked"].get(div.name, ())),
                unfinished_handoffs=sum(
                    owner == div.name for owner, _ in evidence.handoffs
                ),
                pending_handoffs=tuple(pending_ho.get(div.name, ())),
                garden_status=g_status,
                garden_findings=tuple(g_findings[:2]),
            )
        )
    host_findings = tuple(
        f
        for f in latest_findings
        if f.startswith(("systemd:", "events:", "herdr:", "nightly:"))
    )
    return AllDivisionsReport(
        generated_at=moment,
        herdr_ok=herdr_ok,
        garden_latest_status=latest_status,
        host_findings=host_findings,
        divisions=tuple(snaps),
        ungrouped_runs=tuple(ungrouped),
        stale_or_missing=tuple(stale_notes),
    )


def _work_changed(root: Path, since: int) -> bool:
    sources = [
        root / key
        for key in (
            "merge-holds.json",
            "dispatch-worktrees.json",
            "build-heartbeat.json",
            "stop-held.json",
            "sprawl-approvals.json",
            "decisions.json",
            "briefs.json",
            "handoffs.json",
        )
    ]
    for folder in (root / "briefs", root / "handoffs", root / "handoffs/inbox"):
        sources.append(folder)
        sources.extend(folder.glob("*.json"))
    return any(path.exists() and path.stat().st_mtime_ns > since for path in sources)


def ensure_status_report(
    opts: StatusOptions | None = None,
    *,
    runner: Runner | None = None,
    configured: Mapping[str, divisions.Division] | None = None,
) -> StatusReportResult:
    """Return existing fresh status report, or generate one if missing/stale."""
    cfg = StatusOptions() if opts is None else opts
    moment = time.time() if cfg.now is None else cfg.now
    target = cfg.output or status_report_path(cfg.state_dir)
    reason = "refresh" if cfg.force else "missing"
    if not cfg.force and target.is_file():
        try:
            stamp = target.stat()
            age = max(0.0, moment - stamp.st_mtime)
            if _work_changed(
                cfg.state_dir or divisions.state_path(), stamp.st_mtime_ns
            ):
                age = cfg.max_age_s + 1.0
            existing = target.read_text(encoding="utf-8")
        except OSError:
            existing, age = "", cfg.max_age_s + 1.0
        if (
            existing.strip()
            and age <= cfg.max_age_s
            and "- Build stall " not in existing
        ):
            return StatusReportResult(
                target, False, "fresh", extract_summary_line(existing), existing
            )
        reason = "stale"
    report = build_status_report(
        now=moment, state_dir=cfg.state_dir, runner=runner, configured=configured
    )
    markdown = render_markdown(report)
    divisions.atomic_write(target, markdown)
    return StatusReportResult(
        target, True, reason, summary_line(report), markdown, report
    )


def cmd_divisions_report(args: argparse.Namespace) -> int:
    """CLI handler for ``agent-ops divisions --report``."""
    return run_divisions_report_cli(
        args,
        lambda age, force, out: StatusOptions(max_age_s=age, force=force, output=out),
        ensure_status_report,
        build_status_report,
    )
