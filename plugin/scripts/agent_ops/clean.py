"""Deterministic cleaner for finished worker panes and stale session files."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    clean_hold,
    clean_idle,
    clean_idle_store,
    clean_sessions,
    clean_sweep,
    cleanup,
    divisions,
    garden_report,
    interactive,
    interactive_store,
    pane_tmp,
    wake,
)
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

CleanOptions = clean_sweep.CleanOptions
DEFAULT_IDLE_GRACE = clean_sweep.DEFAULT_IDLE_GRACE
DEFAULT_NUDGE_GRACE = clean_sweep.DEFAULT_NUDGE_GRACE
_field = clean_idle_store.field


@dataclass(frozen=True)
class CleanResult:
    """Panes closed or held, sessions pruned, and tmpdirs removed by ``run_clean``."""

    closed_panes: tuple[str, ...]
    pruned_sessions: tuple[Path, ...]
    skipped_errors: tuple[str, ...] = ()
    removed_tmpdirs: tuple[Path, ...] = ()
    held_panes: tuple[str, ...] = ()
    nudged_panes: tuple[str, ...] = ()
    closure_lines: tuple[str, ...] = ()
    held_lines: tuple[str, ...] = ()
    cleanup: cleanup.CleanupResult | None = None


@dataclass(frozen=True)
class _SweepInputs:
    moment: float
    idle: float
    nudge: float
    git: Runner
    dry_run: bool


def _index_by(rows: list[JsonObject], key: str) -> dict[str, JsonObject]:
    return {val: row for row in rows if (val := _field(row, key))}


def _build_pane_env(
    herdr: Runner,
    workspaces: tuple[dict[str, str], dict[str, str]],
    state_dir: Path,
    inputs: _SweepInputs,
    agent_rows: list[JsonObject] | None = None,
) -> clean_sweep.PaneEnv:
    worker_ws, oversee_ws = workspaces
    idle_ctx = clean_idle.load_idle_context(state_dir)
    hold = clean_hold.HoldContext(
        herdr,
        inputs.git,
        clean_hold.load_nudged(state_dir),
        inputs.nudge,
        inputs.dry_run,
        state_dir,
        idle_ctx.brief_runs,
    )
    t_rows = interactive_store.herdr_rows(herdr, ["tab", "list"], "tabs") or []
    a_rows = (
        interactive_store.herdr_rows(herdr, ["agent", "list"], "agents") or []
        if agent_rows is None
        else agent_rows
    )
    tabs = {tid: _field(r, "label") for tid, r in _index_by(t_rows, "tab_id").items()}
    int_panes = frozenset(s.pane_id for s in interactive_store.load_sessions(state_dir))
    return clean_sweep.PaneEnv(
        worker_ws,
        oversee_ws,
        tabs,
        _index_by(a_rows, "pane_id"),
        int_panes,
        idle_ctx,
        clean_idle.load_idle_tracker(state_dir),
        inputs.moment,
        inputs.idle,
        hold,
    )


def _persist(
    sweep: clean_sweep.Sweep, state_dir: Path, pane_rows: list[JsonObject]
) -> None:
    opts, env, acc = sweep.opts, sweep.env, sweep.acc
    if opts.dry_run or not (opts.include_done or opts.include_idle):
        return
    if acc.next_tracked != env.tracked_idle:
        clean_idle.save_idle_tracker(state_dir, acc.next_tracked)
    live = {_field(row, "pane_id") for row in pane_rows}
    acc.hold.save(state_dir, env.hold.nudged, live)


def _clean_panes(
    herdr: Runner,
    opts: CleanOptions,
    state_dir: Path,
    inputs: _SweepInputs,
) -> tuple[clean_sweep.SweepAcc, cleanup.HerdrSnapshot]:
    acc = clean_sweep.SweepAcc()
    workspaces = clean_sessions.classify_workspaces(herdr)
    if workspaces is None:
        return acc, cleanup.HerdrSnapshot(None, None)
    pane_rows = interactive_store.herdr_rows(herdr, ["pane", "list"], "panes")
    if pane_rows is None:
        return acc, cleanup.HerdrSnapshot(None, None)
    agent_rows = interactive_store.herdr_rows(herdr, ["agent", "list"], "agents")
    env = _build_pane_env(
        herdr, workspaces, state_dir, inputs, agent_rows=agent_rows or []
    )
    sweep = clean_sweep.Sweep(env, opts, herdr, acc)
    for row in pane_rows:
        clean_sweep.evaluate_pane(row, sweep)
    stale = clean_sessions.stale_oversee_pane_ids(
        pane_rows,
        env.oversee_ws,
        env.tab_labels,
        env.agents_by_pane,
        env.interactive_panes,
    )
    for pid in stale:
        _ = clean_sweep.attempt_close(sweep, pid, "surplus oversee shell")
    _persist(sweep, state_dir, pane_rows)
    return acc, cleanup.HerdrSnapshot(pane_rows, agent_rows)


def _stale_report(
    root: Path, moment: float, *, dry_run: bool
) -> tuple[list[str], tuple[str, ...]]:
    found = wake.stale_message_findings(root, now=moment)
    if not dry_run:
        wake.escalate_stale_messages(escalate=True, now=moment)
    errors = [line for _division, line in found if "unreadable receipt" in line]
    stale = tuple(
        line for _division, line in found if line.startswith("message: stale")
    )
    return errors, stale


def run_clean(
    opts: CleanOptions | None = None,
    *,
    now: float | None = None,
    runner: Runner | None = None,
    state_dir: Path | None = None,
    git_runner: Runner | None = None,
) -> CleanResult:
    """Close finished or stale idle worker panes, hold busy ones, and prune sessions."""
    cfg = CleanOptions() if opts is None else opts
    moment = time.time() if now is None else now
    cutoff = garden_report.cutoff_time(cfg.session_age, moment)
    inputs = _SweepInputs(
        moment,
        garden_report.cutoff_time(cfg.idle_grace, moment),
        garden_report.cutoff_time(cfg.nudge_grace, moment),
        make_runner("git") if git_runner is None else git_runner,
        cfg.dry_run,
    )
    herdr = make_runner("herdr") if runner is None else runner
    root = divisions.state_path() if state_dir is None else state_dir
    acc, snapshot = _clean_panes(herdr, cfg, root, inputs)
    errors = [*acc.errors, *acc.hold.errors]
    swept = interactive.sweep_interactive_tabs(
        herdr, state_dir=root, dry_run=cfg.dry_run
    )
    closed = (*acc.closed, *swept.closed_panes)
    errors.extend(swept.errors)
    pruned = clean_sessions.prune_sessions(root, cutoff, dry_run=cfg.dry_run)
    tmp_res = pane_tmp.clean_from_herdr(
        herdr,
        closed,
        pane_tmp.TmpCleanOptions(state_dir=state_dir, dry_run=cfg.dry_run, now=moment),
    )
    errors.extend(tmp_res.errors)
    cleaned = cleanup.run_cleanup(
        cleanup.CleanupOptions(
            dry_run=cfg.dry_run,
            apply=cfg.apply,
            apply_worktrees=not cfg.dry_run,
            host_sessions=cfg.host_sessions,
            state_dir=root,
            git=inputs.git,
            herdr=herdr,
            herdr_snapshot=snapshot,
            closed_panes=frozenset(closed),
            now=moment,
        )
    )
    stale_errors, stale_lines = _stale_report(root, moment, dry_run=cfg.dry_run)
    errors.extend(stale_errors)
    verb = "would close" if cfg.dry_run else "closed"
    closure_lines = (
        *(f"{verb} {pane} ({reason})" for pane, reason in acc.closed.items()),
        *(line for line in swept.lines if line.startswith(f"{verb} ")),
        *stale_lines,
    )
    held_lines = tuple(
        f"skipped {pane} ({acc.hold.reasons.get(pane, 'held')})"
        for pane in acc.hold.held
    )
    return CleanResult(
        closed,
        tuple(pruned),
        tuple(errors),
        tmp_res.removed,
        tuple(acc.hold.held),
        tuple(acc.hold.prompted),
        closure_lines,
        held_lines,
        cleaned,
    )
