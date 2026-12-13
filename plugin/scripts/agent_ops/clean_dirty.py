"""Report dirty cwds of worker panes to their division leads, then close the panes."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_idle, clean_idle_store, clean_sweep, dirty_report

if TYPE_CHECKING:
    from agent_ops.dirty_report import DivisionMap
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

_field = clean_idle_store.field
type _Found = dict[str, tuple[dirty_report.DirtyItem, list[str]]]


def _hints(
    rec: DispatchWorktree | None, top: Path, porcelain: str, loaded: DivisionMap
) -> dirty_report.InspectHints:
    wt = Path(rec.worktree).resolve() if rec and rec.worktree else None
    own = rec if rec and wt and top.is_relative_to(wt) else None
    return dirty_report.InspectHints(
        repo=Path(own.repo) if own and own.repo else None,
        division=own.division if own else "",
        status_text=porcelain,
        loaded_divisions=loaded,
    )


def _inspect(
    sweep: clean_sweep.Sweep,
    pane: tuple[JsonObject, JsonObject | None],
    loaded: DivisionMap,
    found: _Found,
) -> None:
    (row, agent), git = pane, sweep.env.hold.git
    rec = clean_idle.dispatch_record_for_pane(sweep.env.idle_ctx, row, agent)
    cwds = (*clean_idle.pane_cwds(row, agent), rec.worktree if rec else "")
    for cwd in dict.fromkeys(cwds):
        if (probe := dirty_report.probe_dirty(git, cwd)) is None:
            continue
        key = str(probe[0])
        if key not in found:
            hints = _hints(rec, *probe, loaded)
            found[key] = (dirty_report.inspect_dirty_path(git, probe[0], hints), [])
        if (pid := _field(row, "pane_id")) not in found[key][1]:
            found[key][1].append(pid)


def _report(sweep: clean_sweep.Sweep, state_dir: Path) -> frozenset[str]:
    found: _Found = {}
    loaded = dirty_report.load_divisions() if sweep.acc.pending else {}
    for row, agent, _, _ in sweep.acc.pending:
        _inspect(sweep, (row, agent), loaded, found)
    items, lines = [item for item, _ in found.values()], sweep.acc.dirty_lines
    if sweep.opts.dry_run or not items:
        lines.extend(
            f"would report dirty cwd {x.worktree} -> {x.division} "
            f"(panes: {', '.join(pids)}, branch: {x.branch})"
            for x, pids in found.values()
        )
        return frozenset()
    try:
        reports = dirty_report.report_dirty_items(
            items, scope="panes", state_dir=state_dir, now=sweep.env.moment
        )
    except (ValueError, OSError) as exc:
        sweep.acc.errors.append(f"dirty-pane report failed: {exc}")
        return frozenset(p for _, pids in found.values() for p in pids)
    lines.extend(
        f"reported {r.count} dirty cwd(s) to {r.division} ({r.brief_id}, {r.handoff_id})"
        for r in reports
    )
    return frozenset()


def close_pending(sweep: clean_sweep.Sweep, state_dir: Path) -> None:
    """Report dirty local cwds of queued panes, then close every pane not blocked.

    Remote panes close without a report: their cwds are not on this host. A pane
    whose report failed stays open and keeps its idle entry.
    """
    from agent_ops import clean_cli

    remote = bool(sweep.env.machine)
    blocked = frozenset[str]() if remote else _report(sweep, state_dir)
    for row, _agent, reason, entry in sweep.acc.pending:
        pid = _field(row, "pane_id")
        closed = pid not in blocked and clean_sweep.attempt_close(sweep, pid, reason)
        if not closed and entry is not None:
            sweep.acc.next_tracked[clean_cli.pane_key(sweep.env.machine, pid)] = entry
    sweep.acc.pending.clear()
