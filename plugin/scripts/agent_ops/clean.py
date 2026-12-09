"""Deterministic cleaner for finished worker panes and stale session files."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_ops import (
    clean_idle,
    clean_idle_store,
    clean_sessions,
    divisions,
    garden_report,
    interactive,
    interactive_store,
    pane_tmp,
)
from agent_ops.commands import Runner, make_runner

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops.jsontypes import JsonObject

_CLOSEABLE_STATUSES = frozenset({"exited", "stopped"})
DEFAULT_IDLE_GRACE = "10m"
_field = clean_idle_store.field


@dataclass(frozen=True)
class CleanOptions:
    """Options controlling one deterministic ``agent-ops clean`` sweep."""

    session_age: str = "7d"
    include_done: bool = True
    include_idle: bool = False
    idle_grace: str = DEFAULT_IDLE_GRACE
    dry_run: bool = False


@dataclass(frozen=True)
class CleanResult:
    """Panes closed, stale sessions pruned, and tmpdirs removed by ``run_clean``."""

    closed_panes: tuple[str, ...]
    pruned_sessions: tuple[Path, ...]
    skipped_errors: tuple[str, ...] = ()
    removed_tmpdirs: tuple[Path, ...] = ()


@dataclass(frozen=True)
class _PaneEnv:
    worker_ws: frozenset[str]
    tab_labels: Mapping[str, str]
    agents_by_pane: Mapping[str, JsonObject]
    interactive_panes: frozenset[str]
    idle_ctx: clean_idle.IdleContext
    tracked_idle: Mapping[str, clean_idle.IdleEntry]
    moment: float
    idle_cutoff: float


@dataclass
class _SweepAcc:
    closed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    next_tracked: dict[str, clean_idle.IdleEntry] = field(default_factory=dict)


def _worker_workspace_ids(herdr: Runner) -> frozenset[str] | None:
    rows = interactive_store.herdr_rows(herdr, ["workspace", "list"], "workspaces")
    if rows is None:
        return None
    return frozenset(
        ws_id
        for row in rows
        if (ws_id := _field(row, "workspace_id"))
        and divisions.is_worker_workspace(_field(row, "label"))
    )


def _is_protected_pane(row: JsonObject, pane_id: str, env: _PaneEnv) -> bool:
    tab_labels = (
        env.tab_labels.get(_field(row, "tab_id"), ""),
        _field(row, "tab_label"),
        _field(row, "label"),
    )
    names = (
        _field(env.agents_by_pane.get(pane_id), "name"),
        _field(row, "name"),
        _field(row, "agent_name"),
    )
    return (
        row.get("focused") is True
        or pane_id in env.interactive_panes
        or any(
            lbl.startswith(interactive_store.INTERACTIVE_PREFIX) for lbl in tab_labels
        )
        or any(who == "oversee" or who.startswith("ovr-") for who in names)
    )


def _immediate_statuses(opts: CleanOptions) -> frozenset[str]:
    allowed = set(_CLOSEABLE_STATUSES)
    if opts.include_done:
        allowed.add("done")
    if opts.include_idle:
        allowed.add("idle")
    return frozenset(allowed)


def _attempt_close(
    herdr: Runner, pane_id: str, *, dry_run: bool, acc: _SweepAcc
) -> bool:
    if dry_run:
        acc.closed.append(pane_id)
        return True
    res = herdr(["pane", "close", pane_id])
    if res.returncode == 0:
        acc.closed.append(pane_id)
        return True
    acc.errors.append(f"{pane_id}: {res.stderr.strip() or res.returncode}")
    return False


def _evaluate_pane(
    row: JsonObject,
    env: _PaneEnv,
    opts: CleanOptions,
    herdr: Runner,
    acc: _SweepAcc,
) -> None:
    pane_id = _field(row, "pane_id")
    if (
        not pane_id
        or _field(row, "workspace_id") not in env.worker_ws
        or _is_protected_pane(row, pane_id, env)
    ):
        return
    agent = env.agents_by_pane.get(pane_id)
    status = (
        (_field(row, "agent_status") or _field(agent, "agent_status")).strip().lower()
    )
    if status in _immediate_statuses(opts):
        _ = _attempt_close(herdr, pane_id, dry_run=opts.dry_run, acc=acc)
        return
    if status != "idle" or not opts.include_done:
        return
    entry = clean_idle.idle_entry_for_pane(
        pane_id, row, agent, env.tracked_idle, env.moment
    )
    close_now = clean_idle.should_close_idle_pane(
        env.idle_ctx, row, agent, entry, env.idle_cutoff
    )
    if not (
        close_now and _attempt_close(herdr, pane_id, dry_run=opts.dry_run, acc=acc)
    ):
        acc.next_tracked[pane_id] = entry


def _index_by(rows: list[JsonObject], key: str) -> dict[str, JsonObject]:
    return {val: row for row in rows if (val := _field(row, key))}


def _build_pane_env(
    herdr: Runner,
    worker_ws: frozenset[str],
    state_dir: Path,
    moment: float,
    idle_cutoff: float,
) -> _PaneEnv:
    tabs = _index_by(
        interactive_store.herdr_rows(herdr, ["tab", "list"], "tabs") or [], "tab_id"
    )
    agents = _index_by(
        interactive_store.herdr_rows(herdr, ["agent", "list"], "agents") or [],
        "pane_id",
    )
    return _PaneEnv(
        worker_ws=worker_ws,
        tab_labels={tid: _field(row, "label") for tid, row in tabs.items()},
        agents_by_pane=agents,
        interactive_panes=frozenset(
            sess.pane_id for sess in interactive_store.load_sessions(state_dir)
        ),
        idle_ctx=clean_idle.load_idle_context(state_dir),
        tracked_idle=clean_idle.load_idle_tracker(state_dir),
        moment=moment,
        idle_cutoff=idle_cutoff,
    )


def _clean_panes(
    herdr: Runner,
    opts: CleanOptions,
    state_dir: Path,
    moment: float,
    idle_cutoff: float,
) -> tuple[list[str], list[str]]:
    worker_ws = _worker_workspace_ids(herdr)
    if worker_ws is None:
        return [], []
    pane_rows = interactive_store.herdr_rows(herdr, ["pane", "list"], "panes")
    if pane_rows is None:
        return [], []
    env = _build_pane_env(herdr, worker_ws, state_dir, moment, idle_cutoff)
    acc = _SweepAcc()
    for row in pane_rows:
        _evaluate_pane(row, env, opts, herdr, acc)
    should_persist = not opts.dry_run and (opts.include_done or opts.include_idle)
    if should_persist and acc.next_tracked != env.tracked_idle:
        clean_idle.save_idle_tracker(state_dir, acc.next_tracked)
    return acc.closed, acc.errors


def run_clean(
    opts: CleanOptions | None = None,
    *,
    now: float | None = None,
    runner: Runner | None = None,
    state_dir: Path | None = None,
) -> CleanResult:
    """Close finished or stale idle worker panes in worker workspaces and prune sessions."""
    cfg = CleanOptions() if opts is None else opts
    moment = time.time() if now is None else now
    cutoff = garden_report.cutoff_time(cfg.session_age, moment)
    idle_cutoff = garden_report.cutoff_time(cfg.idle_grace, moment)
    herdr = make_runner("herdr") if runner is None else runner
    root = divisions.state_path() if state_dir is None else state_dir
    closed, errors = _clean_panes(herdr, cfg, root, moment, idle_cutoff)
    swept = interactive.sweep_interactive_tabs(
        herdr, now=moment, state_dir=root, dry_run=cfg.dry_run
    )
    closed.extend(swept.closed_panes)
    errors.extend(swept.errors)
    pruned = clean_sessions.prune_sessions(root, cutoff, dry_run=cfg.dry_run)
    tmp_opts = pane_tmp.TmpCleanOptions(state_dir=root, dry_run=cfg.dry_run, now=moment)
    tmp_res = pane_tmp.clean_from_herdr(herdr, closed, tmp_opts)
    errors.extend(tmp_res.errors)
    return CleanResult(tuple(closed), tuple(pruned), tuple(errors), tmp_res.removed)
