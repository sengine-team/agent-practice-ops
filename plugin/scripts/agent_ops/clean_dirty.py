"""Report dirty cwds of worker panes to their division leads, then close the panes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_idle,
    clean_idle_store,
    clean_safety,
    clean_synthetic,
    dirty_report,
    divisions,
)
from agent_ops.clean_run_unit_state import live_run_target

if TYPE_CHECKING:
    from agent_ops import clean_sweep
    from agent_ops.dirty_report import DivisionMap
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

_field = clean_idle_store.field
type _Found = dict[str, tuple[dirty_report.DirtyItem, list[str]]]


def _has_prefix(
    vals: tuple[str, ...], pfxs: tuple[str, ...], exact: str | None = None
) -> bool:
    return exact in vals or any(v.startswith(pfxs) for v in vals)


def is_protected_pane(
    row: JsonObject, pid: str, env: clean_sweep.PaneEnv, *, shutdown_all: bool = False
) -> bool:
    """Whether a pane is the cleaner, an interactive tab, or a standing desk."""
    lbls = (
        env.tab_labels.get(_field(row, "tab_id"), ""),
        _field(row, "tab_label"),
        _field(row, "label"),
    )
    who = (
        _field(env.agents_by_pane.get(pid), "name"),
        _field(row, "name"),
        _field(row, "agent_name"),
    )
    gen = divisions.GENERAL_WORKER_LABEL
    pfxs = (divisions.GENERAL_WORKER_TAB_PREFIX, f"{gen}-")
    managed = _has_prefix(lbls, pfxs, gen) or _has_prefix(who, ("ao-",))
    always = (
        (not env.machine and pid == os.environ.get("HERDR_PANE_ID", ""))
        or (env.worker_ws.get(_field(row, "workspace_id")) == gen and not managed)
        or pid in env.interactive_panes
        or any(map(divisions.is_interactive_label, lbls))
    )
    return always or (not shutdown_all and _has_prefix(who, ("ovr-",), "oversee"))


def _hints(
    rec: DispatchWorktree | None, top: Path, porcelain: str, loaded: DivisionMap
) -> dirty_report.InspectHints:
    if rec and rec.worktree and top.is_relative_to(Path(rec.worktree).resolve()):
        return dirty_report.InspectHints(
            repo=Path(rec.repo) if rec.repo else None,
            division=rec.division,
            status_text=porcelain,
            loaded_divisions=loaded,
        )
    return dirty_report.InspectHints(status_text=porcelain, loaded_divisions=loaded)


def _inspect(
    sweep: clean_sweep.Sweep,
    pane: tuple[JsonObject, JsonObject | None],
    context: tuple[DivisionMap, frozenset[str]],
    found: _Found,
) -> None:
    (row, agent), (loaded, closing) = pane, context
    git, env = sweep.env.hold.git, sweep.env
    did = clean_idle.dispatch_id_for_pane(env.idle_ctx, row, agent)
    rec = clean_idle.dispatch_record_for_pane(env.idle_ctx, row, agent, launch_id=did)
    cwds = env.hold.cwd_filter(rec, did, clean_idle.pane_cwds(row, agent))
    for cwd in dict.fromkeys(cwds):
        hit = live_run_target(cwd, env.idle_ctx.live_runs)
        if hit and (wp := env.run_panes.get(str(hit[0]))) and (wp.panes - closing):
            continue
        if (probe := dirty_report.probe_dirty(git, cwd)) is None:
            continue
        if (key := str(probe[0])) not in found:
            hints = _hints(rec, *probe, loaded)
            found[key] = (dirty_report.inspect_dirty_path(git, probe[0], hints), [])
        if (pid := _field(row, "pane_id")) not in found[key][1]:
            found[key][1].append(pid)


def _report(sweep: clean_sweep.Sweep, state_dir: Path) -> frozenset[str]:
    found: _Found = {}
    loaded = dirty_report.load_divisions() if sweep.acc.pending else {}
    closing = frozenset(_field(r, "pane_id") for r, _, _, _ in sweep.acc.pending)
    for row, agent, _, _ in sweep.acc.pending:
        _inspect(sweep, (row, agent), (loaded, closing), found)
    items, lines = [item for item, _ in found.values()], sweep.acc.dirty_lines
    if sweep.opts.dry_run or not items:
        lines.extend(
            f"would report dirty cwd {x.worktree} -> {x.division} (panes: {', '.join(ps)}, branch: {x.branch})"
            for x, ps in found.values()
        )
        return frozenset()
    try:
        reps = dirty_report.report_dirty_items(
            items, scope="panes", state_dir=state_dir, now=sweep.env.moment
        )
    except (ValueError, OSError, divisions.StateReadError) as exc:
        sweep.acc.errors.append(f"dirty-pane report failed: {exc}")
        return frozenset(p for _, pids in found.values() for p in pids)
    lines.extend(
        f"reported {r.count} dirty cwd(s) to {r.division} ({r.brief_id})" for r in reps
    )
    return frozenset()


def attempt_close(sweep: clean_sweep.Sweep, pane_id: str, reason: str) -> bool:
    """Close a pane and record the result and reason in the sweep."""
    acc = sweep.acc
    key = clean_idle_store.pane_key(sweep.env.machine, pane_id)
    reason = acc.hold.close_reason(key, reason)
    if sweep.opts.dry_run:
        acc.closed[key] = reason
        return True
    res = sweep.herdr(["pane", "close", pane_id])
    if res.returncode == 0:
        acc.closed[key] = clean_synthetic.after_close(sweep.env.hold, pane_id, reason)
        return True
    acc.errors.append(f"{key}: {res.stderr.strip() or res.returncode}")
    return False


def close_pending(sweep: clean_sweep.Sweep, state_dir: Path) -> None:
    """Report dirty local cwds of queued panes, then close panes not blocked."""
    blocked = frozenset[str]() if sweep.env.machine else _report(sweep, state_dir)
    for row, agent, reason, entry in sweep.acc.pending:
        pid = _field(row, "pane_id")
        if issue := clean_safety.refusal(sweep, row, agent, reason):
            sweep.acc.hold.hold_pane(pid, issue)
            blocked = blocked | {pid}
        closed = pid not in blocked and attempt_close(sweep, pid, reason)
        entry = entry or clean_synthetic.retry_entry(sweep.env.hold, pid)
        if not closed and entry is not None:
            sweep.acc.next_tracked[
                clean_idle_store.pane_key(sweep.env.machine, pid)
            ] = entry
    sweep.acc.pending.clear()
