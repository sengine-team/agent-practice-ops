"""Deterministic cleaner for finished worker panes and stale session files."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import (
    clean_cli,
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
    from collections.abc import Sequence
    from pathlib import Path

    from agent_ops.commands import CommandResult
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
class _SweepSpec:
    opts: CleanOptions
    state_dir: Path
    moment: float
    idle: float
    nudge: float
    git: Runner
    target: clean_cli.OffloadTarget | None = None


def _index_by(rows: list[JsonObject], key: str) -> dict[str, JsonObject]:
    return {val: row for row in rows if (val := _field(row, key))}


def _build_pane_env(
    herdr: Runner,
    workspaces: tuple[dict[str, str], dict[str, str]],
    spec: _SweepSpec,
) -> clean_sweep.PaneEnv:
    worker_ws, oversee_ws = workspaces
    tgt, state_dir = spec.target, spec.state_dir
    idle_ctx = clean_idle.load_idle_context(state_dir, tgt.names if tgt else ())
    t_rows = interactive_store.herdr_rows(herdr, ["tab", "list"], "tabs") or []
    a_rows = interactive_store.herdr_rows(herdr, ["agent", "list"], "agents") or []
    tabs = {tid: _field(r, "label") for tid, r in _index_by(t_rows, "tab_id").items()}
    local_int = frozenset(s.pane_id for s in interactive_store.load_sessions(state_dir))
    int_panes: frozenset[str] = frozenset() if tgt else local_int
    ssh_host, ws_roots = (tgt.ssh_host, tgt.workspace_roots) if tgt else ("", ())
    tracked = clean_idle.load_idle_tracker(state_dir)
    nudged = clean_hold.load_nudged(state_dir)
    hold = clean_hold.HoldContext(
        herdr,
        spec.git,
        nudged,
        spec.nudge,
        spec.opts.dry_run,
        state_dir,
        idle_ctx.brief_runs,
        ssh_host,
        ws_roots,
    )
    return clean_sweep.PaneEnv(
        worker_ws,
        oversee_ws,
        tabs,
        _index_by(a_rows, "pane_id"),
        int_panes,
        idle_ctx,
        tracked,
        spec.moment,
        spec.idle,
        hold,
        f"{tgt.herdr_machine}/" if tgt else "",
    )


def _sweep_one(
    herdr: Runner, spec: _SweepSpec, acc: clean_sweep.SweepAcc
) -> set[str] | None:
    workspaces = clean_sessions.classify_workspaces(herdr)
    if workspaces is None:
        return None
    pane_rows = interactive_store.herdr_rows(herdr, ["pane", "list"], "panes")
    if pane_rows is None:
        return None
    env = _build_pane_env(herdr, workspaces, spec)
    sweep = clean_sweep.Sweep(env, spec.opts, herdr, acc)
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
    return {f"{env.key_prefix}{_field(row, 'pane_id')}" for row in pane_rows}


def _bind(herdr: Runner, machine: str) -> Runner:
    def run(args: Sequence[str]) -> CommandResult:
        return herdr(["--machine", machine, *args])

    return run


def _clean_panes(
    herdr: Runner, base: _SweepSpec
) -> tuple[clean_sweep.SweepAcc, tuple[str, ...]]:
    acc, state_dir, opts = clean_sweep.SweepAcc(), base.state_dir, base.opts
    prev_idle, prev_nudged = (
        clean_idle.load_idle_tracker(state_dir),
        clean_hold.load_nudged(state_dir),
    )
    live_keys: set[str] = set()
    local_closed: tuple[str, ...] = ()
    for tgt in (
        None,
        *clean_cli.offload_targets(cleanup.host_config.host_config_path()),
    ):
        bound = _bind(herdr, tgt.herdr_machine) if tgt else herdr
        spec = _SweepSpec(
            opts, state_dir, base.moment, base.idle, base.nudge, base.git, tgt
        )
        live = _sweep_one(bound, spec, acc)
        if tgt is None:
            local_closed = tuple(acc.closed)
        prefix = f"{tgt.herdr_machine}/" if tgt else ""
        live_keys.update(
            clean_idle_store.keep_unreachable(
                prev_idle, prev_nudged, acc.next_tracked, prefix
            )
            if live is None
            else live
        )
    if not opts.dry_run and (opts.include_done or opts.include_idle):
        if acc.next_tracked != prev_idle:
            clean_idle.save_idle_tracker(state_dir, acc.next_tracked)
        acc.hold.save(state_dir, prev_nudged, live_keys)
    return acc, local_closed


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
    herdr = make_runner("herdr") if runner is None else runner
    root = divisions.state_path() if state_dir is None else state_dir
    git = make_runner("git") if git_runner is None else git_runner
    base = _SweepSpec(
        cfg,
        root,
        moment,
        garden_report.cutoff_time(cfg.idle_grace, moment),
        garden_report.cutoff_time(cfg.nudge_grace, moment),
        git,
    )
    acc, local_closed = _clean_panes(herdr, base)
    errors = [*acc.errors, *acc.hold.errors]
    swept = interactive.sweep_interactive_tabs(
        herdr, state_dir=root, dry_run=cfg.dry_run
    )
    closed = (*acc.closed, *swept.closed_panes)
    errors.extend(swept.errors)
    pruned = clean_sessions.prune_sessions(root, cutoff, dry_run=cfg.dry_run)
    tmp_opts = pane_tmp.TmpCleanOptions(
        state_dir=state_dir, dry_run=cfg.dry_run, now=moment
    )
    tmp_res = pane_tmp.clean_from_herdr(
        herdr, (*local_closed, *swept.closed_panes), tmp_opts
    )
    errors.extend(tmp_res.errors)
    cleaned = cleanup.run_for_pass(
        apply=cfg.apply,
        dry_run=cfg.dry_run,
        host_sessions=cfg.host_sessions,
        state_dir=root,
        git=git,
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
        f"skipped {p} ({acc.hold.reasons.get(p, 'held')})" for p in acc.hold.held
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
