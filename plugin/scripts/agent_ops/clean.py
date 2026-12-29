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
    clean_pane_retirement,
    clean_receipt,
    clean_remote,
    clean_run_unit_state,
    clean_run_units,
    clean_sessions,
    clean_stale_reap,
    clean_sweep,
    clean_synthetic,
    clean_wait,
    cleanup,
    divisions,
    executor_panes,
    garden_report,
    interactive,
    interactive_store,
    pane_tmp,
    stop_defer,
)
from agent_ops.commands import COMMAND_TIMEOUT, Runner, make_runner

if TYPE_CHECKING:
    from pathlib import Path

    from agent_ops.clean_remote import OffloadMachine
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
    receipt: float
    orphan_receipt: float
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
) -> clean_sweep.PaneEnv | None:
    worker_ws, oversee_ws = workspaces
    host_name, mach, ssh_host, root, a_rows = machine
    sd = i.root
    ic = clean_idle.load_idle_context(sd, host_name)
    nm, nudged = clean_wait.load_never_merge(sd), clean_hold.load_nudged(sd)
    sup_merged, auto_check = cleanup.auto_reap_checker(sd, i.git, bool(mach), i.moment)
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
        sup_merged,
        auto_check,
        receipt_cutoff=i.receipt,
        orphan_receipt_cutoff=i.orphan_receipt,
    )
    t_rows = interactive_store.herdr_rows(herdr, ["tab", "list"], "tabs")
    if t_rows is None:
        return None
    tabs = {_field(r, "tab_id"): _field(r, "label") for r in t_rows}
    tabs.pop("", None)
    agents = {_field(r, "pane_id"): r for r in a_rows}
    agents.pop("", None)
    s_ids = () if mach else (s.pane_id for s in interactive_store.load_sessions(sd))
    rp = clean_run_units.index_run_panes(pane_rows, agents, worker_ws, ic.live_runs)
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
        rp,
        mach,
        (ssh_host, root),
        stale_errors={} if mach else executor_panes.stale_errors(sd, i.moment),
    )


def _sweep_machine(
    herdr: Runner,
    opts: CleanOptions,
    inputs: _SweepInputs,
    shared: tuple[clean_sweep.SweepAcc, set[str], OffloadMachine],
) -> cleanup.HerdrSnapshot | None:
    acc, live, remote = shared
    fetched = clean_remote.fetch_machine(herdr, opts.shutdown_all, remote[1])
    if isinstance(fetched, bool):
        return cleanup.HerdrSnapshot([], []) if fetched else None
    workspaces, pane_rows, agent_rows = fetched
    env = _build_pane_env(herdr, workspaces, inputs, (*remote, agent_rows), pane_rows)
    if env is None:
        return None
    sweep = clean_sweep.Sweep(env, opts, herdr, acc)
    for row in pane_rows:
        clean_sweep.evaluate_pane(row, sweep)
    if getattr(herdr, "timed_out", False):
        return None
    clean_dirty.close_pending(sweep, inputs.root)
    if not (remote[1] or opts.shutdown_all):
        clean_pane_retirement.retire(sweep, pane_rows)
        clean_stale_reap.reap_stale(sweep, pane_rows)
        stale = clean_sessions.stale_oversee_pane_ids(
            pane_rows,
            env.oversee_ws,
            env.tab_labels,
            env.agents_by_pane,
            env.interactive_panes,
        )
        for pid in stale:
            _ = clean_dirty.attempt_close(sweep, pid, "surplus oversee shell")
    if getattr(herdr, "timed_out", False):
        return None
    pids = {_field(r, "pane_id") for r in pane_rows} - {""}
    live.update(map(partial(clean_idle_store.pane_key, remote[1]), pids))
    return cleanup.HerdrSnapshot(pane_rows, agent_rows)


def _sweep_one(
    t: OffloadMachine, herdr: Runner, opts: CleanOptions, inputs: _SweepInputs
) -> tuple[
    OffloadMachine, clean_sweep.SweepAcc, set[str], cleanup.HerdrSnapshot | None
]:
    ra, rl = clean_sweep.SweepAcc(), set[str]()
    r_h = clean_remote.RemoteRunner(herdr, t[1]) if t[1] else herdr
    return t, ra, rl, _sweep_machine(r_h, opts, inputs, (ra, rl, t))


def _sweep_panes(
    herdr: Runner, opts: CleanOptions, inputs: _SweepInputs
) -> tuple[clean_sweep.SweepAcc, cleanup.HerdrSnapshot]:
    acc, live = clean_sweep.SweepAcc(), set[str]()
    targets: list[OffloadMachine] = [
        ("", "", "", ""),
        *clean_remote.enabled_offload_machines(),
    ]
    results = clean_remote.run_parallel(
        partial(_sweep_one, herdr=herdr, opts=opts, inputs=inputs), targets
    )
    _, local_acc, local_live, local = results[0]
    acc.merge(local_acc)
    live.update(local_live)
    ran, skipped = local is not None, list[str]()
    for target, ra, rl, snap in results[1:]:
        ran |= snap is not None
        if snap is not None or ra.closed or ra.errors:
            acc.merge(ra)
        (live.update(rl) if snap is not None else skipped.append(f"{target[1]}/"))
    if ran and not opts.dry_run and (opts.include_done or opts.include_idle):
        clean_idle_store.persist_idle_state(
            inputs.root, acc.next_tracked, live, skipped
        )
        acc.hold.save(inputs.root, clean_hold.load_nudged(inputs.root), live)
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
    valid_snap = snap if None not in (snap.panes, snap.agents) else None
    g = cleanup.cleanup_tmp.pane_guard(
        i.root, now=i.moment, snap=valid_snap, closed_panes=frozenset(loc)
    )
    t = pane_tmp.TmpCleanOptions(
        i.state_dir, dry_run=cfg.dry_run, now=i.moment, guard=g
    )
    t_res = clean_run_unit_state.clean_tmp_with_snap(
        herdr, valid_snap.panes if valid_snap else None, loc, t
    )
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
    i = _SweepInputs(
        m,
        cut(cfg.idle_grace, m),
        cut(cfg.nudge_grace, m),
        cut(clean_wait.WAIT_EXPIRY, m),
        cut(clean_synthetic.RECEIPT_GRACE, m),
        cut(clean_synthetic.ORPHAN_RECEIPT_GRACE, m),
        git,
        cfg.dry_run,
        root,
        state_dir,
    )
    herdr = make_runner("herdr") if runner is None else runner
    tok = COMMAND_TIMEOUT.set(min(10.0, COMMAND_TIMEOUT.get()))
    try:
        acc, snap = _sweep_panes(herdr, cfg, i)
        clean_wait.report_expired(
            root, acc.closed, acc.hold.expired, dry_run=cfg.dry_run
        )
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
            pruned, rm_tmp, tmp_e, cleaned = _clean_disk(cfg, herdr, i, snap, closed)
        s_e, s_lines = clean_wait.stale_report(root, m)
        stops = stop_defer.recheck(
            herdr, partial(clean_receipt.pane_is_live, herdr), m, dry_run=cfg.dry_run
        )
    finally:
        COMMAND_TIMEOUT.reset(tok)
    h, verb = acc.hold, "would close" if cfg.dry_run else "closed"
    errs = (*acc.errors, *h.errors, *swept.errors, *tmp_e, *h_e, *s_e)
    c_lines = (
        *(f"{verb} {p} ({r})" for p, r in (acc.closed | acc.pane_only).items()),
        *(x for x in swept.lines if x.startswith(f"{verb} ")),
        *h_lines,
        *s_lines,
        *stops,
    )
    h_out = tuple(f"skipped {p} ({h.reasons.get(p, 'held')})" for p in h.held)
    return CleanResult(
        (*closed, *acc.pane_only),
        pruned,
        errs,
        rm_tmp,
        tuple(h.held),
        tuple(h.prompted),
        c_lines,
        h_out,
        cleaned,
        tuple(acc.dirty_lines),
    )
