"""Deterministic cleaner for finished worker panes and stale session files."""

from __future__ import annotations

import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from agent_ops import (
    clean_dirty,
    clean_hold,
    clean_idle,
    clean_idle_store,
    clean_sessions,
    clean_sweep,
    clean_wait,
    cleanup,
    divisions,
    garden_report,
    interactive,
    interactive_store,
    pane_tmp,
    stop_defer,
    wake,
)
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.clean_cli import OffloadMachine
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
    dirty_lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class _SweepInputs:
    moment: float
    idle: float
    nudge: float
    wait: float
    git: Runner
    dry_run: bool


def _index_by(rows: list[JsonObject], key: str) -> dict[str, JsonObject]:
    return {val: row for row in rows if (val := _field(row, key))}


def _build_pane_env(
    herdr: Runner,
    workspaces: tuple[dict[str, str], dict[str, str]],
    state_dir: Path,
    inputs: _SweepInputs,
    machine: tuple[str, str, str, str, list[JsonObject]],
) -> clean_sweep.PaneEnv:
    worker_ws, oversee_ws = workspaces
    host_name, herdr_machine, ssh_host, root, a_rows = machine
    idle_ctx = clean_idle.load_idle_context(state_dir, host_name)
    nudged = clean_hold.load_nudged(state_dir)
    hold = clean_hold.HoldContext(
        herdr,
        inputs.git,
        nudged,
        inputs.nudge,
        inputs.dry_run,
        state_dir,
        idle_ctx.brief_runs,
        idle_ctx.waiting,
        clean_wait.load_never_merge(state_dir),
        inputs.wait,
    )
    t_rows = interactive_store.herdr_rows(herdr, ["tab", "list"], "tabs") or []
    tabs = {tid: _field(r, "label") for tid, r in _index_by(t_rows, "tab_id").items()}
    int_panes: frozenset[str] = (
        frozenset()
        if herdr_machine
        else frozenset(s.pane_id for s in interactive_store.load_sessions(state_dir))
    )
    tracked = clean_idle.load_idle_tracker(state_dir)
    return clean_sweep.PaneEnv(
        worker_ws,
        oversee_ws,
        tabs,
        _index_by(a_rows, "pane_id"),
        int_panes,
        idle_ctx,
        tracked,
        inputs.moment,
        inputs.idle,
        hold,
        herdr_machine,
        (ssh_host, root),
    )


def _sweep_machine(
    herdr: Runner,
    opts: CleanOptions,
    state_dir: Path,
    inputs: _SweepInputs,
    shared: tuple[clean_sweep.SweepAcc, set[str], OffloadMachine],
) -> cleanup.HerdrSnapshot | None:
    from agent_ops import clean_cli

    acc, live, remote = shared
    workspaces = clean_sessions.classify_workspaces(herdr)
    if workspaces is None:
        return None
    pane_rows = interactive_store.herdr_rows(herdr, ["pane", "list"], "panes")
    if pane_rows is None:
        return None
    agent_rows = interactive_store.herdr_rows(herdr, ["agent", "list"], "agents")
    env = _build_pane_env(
        herdr, workspaces, state_dir, inputs, (*remote, agent_rows or [])
    )
    sweep = clean_sweep.Sweep(env, opts, herdr, acc)
    for row in pane_rows:
        clean_sweep.evaluate_pane(row, sweep)
    clean_dirty.close_pending(sweep, state_dir)
    if not remote[1]:
        stale = clean_sessions.stale_oversee_pane_ids(
            pane_rows,
            env.oversee_ws,
            env.tab_labels,
            env.agents_by_pane,
            env.interactive_panes,
        )
        for pid in stale:
            _ = clean_dirty.attempt_close(sweep, pid, "surplus oversee shell")
    live.update(
        clean_cli.pane_key(remote[1], pid)
        for row in pane_rows
        if (pid := _field(row, "pane_id"))
    )
    return cleanup.HerdrSnapshot(pane_rows, agent_rows)


def _clean_panes(
    herdr: Runner,
    opts: CleanOptions,
    state_dir: Path,
    inputs: _SweepInputs,
) -> tuple[clean_sweep.SweepAcc, cleanup.HerdrSnapshot]:
    from agent_ops import clean_cli

    acc = clean_sweep.SweepAcc()
    live: set[str] = set()
    local = _sweep_machine(
        herdr, opts, state_dir, inputs, (acc, live, ("", "", "", ""))
    )
    ran = local is not None
    skipped: list[str] = []
    for target in clean_cli.enabled_offload_machines():
        remote_ran = (
            _sweep_machine(
                clean_cli.bind_remote(herdr, target[1]),
                opts,
                state_dir,
                inputs,
                (acc, live, target),
            )
            is not None
        )
        ran = ran or remote_ran
        if not remote_ran:
            skipped.append(f"{target[1]}/")
    if ran and not opts.dry_run and (opts.include_done or opts.include_idle):
        tracked = clean_idle.load_idle_tracker(state_dir)
        for key, entry in tracked.items():
            if any(key.startswith(pfx) for pfx in skipped):
                acc.next_tracked.setdefault(key, entry)
                live.add(key)
        if acc.next_tracked != tracked:
            clean_idle.save_idle_tracker(state_dir, acc.next_tracked)
        acc.hold.save(state_dir, clean_hold.load_nudged(state_dir), live)
    return acc, local or cleanup.HerdrSnapshot(None, None)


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
        garden_report.cutoff_time(clean_wait.WAIT_EXPIRY, moment),
        make_runner("git") if git_runner is None else git_runner,
        cfg.dry_run,
    )
    herdr = make_runner("herdr") if runner is None else runner
    root = divisions.state_path() if state_dir is None else state_dir
    acc, snapshot = _clean_panes(herdr, cfg, root, inputs)
    clean_wait.report_expired(root, acc.closed, acc.hold.expired, dry_run=cfg.dry_run)
    swept = interactive.sweep_interactive_tabs(
        herdr, state_dir=root, dry_run=cfg.dry_run
    )
    closed = (*acc.closed, *swept.closed_panes)
    pruned = clean_sessions.prune_sessions(root, cutoff, dry_run=cfg.dry_run)
    local_closed = tuple(p for p in closed if "/" not in p)
    tmp_opt = pane_tmp.TmpCleanOptions(
        state_dir=state_dir,
        dry_run=cfg.dry_run,
        now=moment,
        guard=cleanup.cleanup_tmp.pane_guard(root, now=moment),
    )
    tmp_res = pane_tmp.clean_from_herdr(herdr, local_closed, tmp_opt)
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
            closed_panes=frozenset(local_closed),
            now=moment,
        )
    )
    stale_errors, stale_lines = _stale_report(root, moment, dry_run=cfg.dry_run)
    held_stops = stop_defer.recheck(
        herdr,
        partial(clean_hold.has_live_work, herdr),
        moment,
        dry_run=cfg.dry_run,
    )
    errors = [
        *acc.errors,
        *acc.hold.errors,
        *swept.errors,
        *tmp_res.errors,
        *stale_errors,
    ]
    verb = "would close" if cfg.dry_run else "closed"
    closure_lines = (
        *(f"{verb} {pane} ({reason})" for pane, reason in acc.closed.items()),
        *(line for line in swept.lines if line.startswith(f"{verb} ")),
        *stale_lines,
        *held_stops,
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
        tuple(acc.dirty_lines),
    )
