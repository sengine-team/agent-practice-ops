"""Deterministic cleaner for finished worker panes and stale session files."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING

from agent_ops import (
    clean_dirty,
    clean_hold,
    clean_idle,
    clean_idle_store,
    clean_run_units,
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
    root: Path
    state_dir: Path | None


def _build_pane_env(
    herdr: Runner,
    workspaces: tuple[dict[str, str], dict[str, str]],
    i: _SweepInputs,
    machine: tuple[str, str, str, str, list[JsonObject]],
    pane_rows: list[JsonObject],
) -> clean_sweep.PaneEnv:
    worker_ws, oversee_ws = workspaces
    host_name, mach, ssh_host, root, a_rows = machine
    sd = i.root
    ic = clean_idle.load_idle_context(sd, host_name)
    nm, nudged = clean_wait.load_never_merge(sd), clean_hold.load_nudged(sd)
    hold = clean_hold.HoldContext(
        herdr,
        i.git,
        nudged,
        i.nudge,
        i.dry_run,
        sd,
        ic.brief_runs,
        ic.waiting,
        nm,
        i.wait,
    )
    t_rows = interactive_store.herdr_rows(herdr, ["tab", "list"], "tabs") or []
    tabs = {tid: _field(r, "label") for r in t_rows if (tid := _field(r, "tab_id"))}
    agents = {pid: r for r in a_rows if (pid := _field(r, "pane_id"))}
    s_ids = () if mach else (s.pane_id for s in interactive_store.load_sessions(sd))
    return clean_sweep.PaneEnv(
        worker_ws,
        oversee_ws,
        tabs,
        agents,
        frozenset(s_ids),
        ic,
        clean_idle.load_idle_tracker(sd),
        i.moment,
        i.idle,
        hold,
        clean_run_units.index_run_panes(pane_rows, agents, worker_ws, ic.live_runs),
        mach,
        (ssh_host, root),
    )


def _sweep_machine(
    herdr: Runner,
    opts: CleanOptions,
    inputs: _SweepInputs,
    shared: tuple[clean_sweep.SweepAcc, set[str], OffloadMachine],
) -> cleanup.HerdrSnapshot | None:
    from agent_ops import clean_cli

    acc, live, remote = shared
    workspaces = clean_sessions.classify_workspaces(herdr)
    pane_rows = (
        interactive_store.herdr_rows(herdr, ["pane", "list"], "panes")
        if workspaces is not None
        else None
    )
    if workspaces is None or pane_rows is None:
        return None
    agent_rows = interactive_store.herdr_rows(herdr, ["agent", "list"], "agents")
    mach = (*remote, agent_rows or [])
    env = _build_pane_env(herdr, workspaces, inputs, mach, pane_rows)
    sweep = clean_sweep.Sweep(env, opts, herdr, acc)
    for row in pane_rows:
        clean_sweep.evaluate_pane(row, sweep)
    clean_dirty.close_pending(sweep, inputs.root)
    if not remote[1] and not opts.shutdown_all:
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
    herdr: Runner, opts: CleanOptions, inputs: _SweepInputs
) -> tuple[clean_sweep.SweepAcc, cleanup.HerdrSnapshot]:
    from agent_ops import clean_cli

    acc, live, sd = clean_sweep.SweepAcc(), set[str](), inputs.root
    local = _sweep_machine(herdr, opts, inputs, (acc, live, ("", "", "", "")))
    ran, skipped = local is not None, list[str]()
    for target in clean_cli.enabled_offload_machines():
        r_herdr = clean_cli.bind_remote(herdr, target[1])
        ok = _sweep_machine(r_herdr, opts, inputs, (acc, live, target)) is not None
        ran |= ok
        if not ok:
            skipped.append(f"{target[1]}/")
    if ran and not opts.dry_run and (opts.include_done or opts.include_idle):
        tracked = clean_idle.load_idle_tracker(sd)
        for key, entry in tracked.items():
            if any(key.startswith(pfx) for pfx in skipped):
                acc.next_tracked.setdefault(key, entry)
                live.add(key)
        if acc.next_tracked != tracked:
            clean_idle.save_idle_tracker(sd, acc.next_tracked)
        acc.hold.save(sd, clean_hold.load_nudged(sd), live)
    return acc, local or cleanup.HerdrSnapshot(None, None)


def _clean_disk(
    cfg: CleanOptions,
    herdr: Runner,
    i: _SweepInputs,
    snap: cleanup.HerdrSnapshot,
    closed: tuple[str, ...],
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[str, ...], cleanup.CleanupResult]:
    cutoff = garden_report.cutoff_time(cfg.session_age, i.moment)
    pruned = tuple(clean_sessions.prune_sessions(i.root, cutoff, dry_run=cfg.dry_run))
    loc = tuple(p for p in closed if "/" not in p)
    guard = cleanup.cleanup_tmp.pane_guard(i.root, now=i.moment)
    t_opt = pane_tmp.TmpCleanOptions(
        i.state_dir, dry_run=cfg.dry_run, now=i.moment, guard=guard
    )
    t_res = pane_tmp.clean_from_herdr(herdr, loc, t_opt)
    c_opt = cleanup.CleanupOptions(
        cfg.dry_run,
        cfg.apply,
        not cfg.dry_run,
        cfg.host_sessions,
        i.root,
        None,
        i.git,
        herdr,
        snap,
        frozenset(loc),
        i.moment,
    )
    return pruned, t_res.removed, t_res.errors, cleanup.run_cleanup(c_opt)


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
    if cfg.shutdown_all and not cfg.apply:
        cfg = replace(cfg, dry_run=True)
    m = time.time() if now is None else now
    root = divisions.state_path() if state_dir is None else state_dir
    cut = garden_report.cutoff_time
    git = make_runner("git") if git_runner is None else git_runner
    inputs = _SweepInputs(
        m,
        cut(cfg.idle_grace, m),
        cut(cfg.nudge_grace, m),
        cut(clean_wait.WAIT_EXPIRY, m),
        git,
        cfg.dry_run,
        root,
        state_dir,
    )
    herdr = make_runner("herdr") if runner is None else runner
    acc, snap = _clean_panes(herdr, cfg, inputs)
    clean_wait.report_expired(root, acc.closed, acc.hold.expired, dry_run=cfg.dry_run)
    swept = interactive.sweep_interactive_tabs(
        herdr, state_dir=root, dry_run=cfg.dry_run
    )
    closed = (*acc.closed, *swept.closed_panes)
    if cfg.shutdown_all:
        pruned, rm_tmp, tmp_e, cleaned = (), (), (), None
        h_lines, h_e = clean_wait.handoff_oversee(
            root, m, acc.closed, dry_run=cfg.dry_run
        )
    else:
        h_lines, h_e = (), ()
        pruned, rm_tmp, tmp_e, cleaned = _clean_disk(cfg, herdr, inputs, snap, closed)
    s_e, s_lines = clean_wait.stale_report(root, m, dry_run=cfg.dry_run)
    stops = stop_defer.recheck(
        herdr, partial(clean_hold.has_live_work, herdr), m, dry_run=cfg.dry_run
    )
    h = acc.hold
    errors = (*acc.errors, *h.errors, *swept.errors, *tmp_e, *h_e, *s_e)
    verb = "would close" if cfg.dry_run else "closed"
    c_lines = (
        *(f"{verb} {p} ({r})" for p, r in acc.closed.items()),
        *(x for x in swept.lines if x.startswith(f"{verb} ")),
        *h_lines,
        *s_lines,
        *stops,
    )
    h_out = tuple(f"skipped {p} ({h.reasons.get(p, 'held')})" for p in h.held)
    return CleanResult(
        closed,
        pruned,
        errors,
        rm_tmp,
        tuple(h.held),
        tuple(h.prompted),
        c_lines,
        h_out,
        cleaned,
        tuple(acc.dirty_lines),
    )
