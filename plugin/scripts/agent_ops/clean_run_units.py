"""Hold active run worktree panes while closing superseded or clean finished units."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import clean_idle, clean_idle_store, clean_receipt, clean_wait
from agent_ops import clean_run_unit_state as _st

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_ops.clean_hold import HoldContext
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

_CLOSABLE = frozenset({"blocked", "failed", "done"})
_field = clean_idle_store.field


def index_run_panes(
    pane_rows: Sequence[JsonObject],
    agents: Mapping[str, JsonObject],
    worker_ws: Mapping[str, str],
    live_runs: frozenset[str],
) -> dict[str, _st.WorktreePanes]:
    """Summarize worker panes, active panes, and newest pane per run-unit worktree."""
    by_wt: dict[str, list[tuple[str, bool, tuple[int, int, str]]]] = {}
    for order, row in enumerate(pane_rows) if live_runs else ():
        pid = _field(row, "pane_id")
        if not pid or _field(row, "workspace_id") not in worker_ws:
            continue
        ag = agents.get(pid)
        st = _st.pane_status(row, ag)
        if ag is None and st in ("", "unknown"):
            continue
        item = (pid, st == "working", (_st.pane_seq(row, ag), order, pid))
        for raw in clean_idle.pane_cwds(row, ag):
            hit = _st.live_run_target(raw, live_runs)
            if hit is not None and hit[2] not in ("", "integration"):
                by_wt.setdefault(str(hit[0]), []).append(item)
    return {
        w: _st.WorktreePanes(
            frozenset(p for p, _, _ in xs),
            frozenset(p for p, a, _ in xs if a),
            max(r for _, _, r in xs)[2],
        )
        for w, xs in by_wt.items()
    }


def _unit_hold_reason(
    ctx: clean_idle.IdleContext,
    git: Runner,
    target: tuple[Path, str, str],
    pid: str,
    wp: _st.WorktreePanes,
) -> str:
    wt, run_id, unit_id = target
    if ctx.remote or unit_id in ("", "integration"):
        return "live run worktree"
    if wp.working - {pid}:
        return ""
    res = git(["-C", str(wt), "rev-parse", "--git-common-dir"])
    raw = res.stdout.strip() if res.returncode == 0 else ""
    if not raw:
        return "" if wp.newest and wp.newest != pid else "live run worktree"
    store = (wt / raw).resolve() / "agent-ops" / run_id
    status, latest, merged = _st.unit_state(ctx.state_dir, store, run_id, unit_id)
    if pid != (latest or wp.newest or pid):
        return ""
    if status not in _CLOSABLE and not merged:
        return "live run worktree"
    dirty = clean_receipt.worktree_is_dirty(git, str(wt))
    return "uncommitted worktree changes" if dirty else ""


def live_run_hold_reason(
    ctx: clean_idle.IdleContext,
    git: Runner,
    pane: JsonObject,
    ag: JsonObject | None,
    run_panes: Mapping[str, _st.WorktreePanes] | None = None,
) -> str:
    """Return why a pane in a live run worktree stays open, or empty if safe to close."""
    pid = _field(pane, "pane_id")
    done = _st.pane_status(pane, ag) in _st.FINISHED_STATUSES
    for raw in clean_idle.pane_cwds(pane, ag):
        hit = _st.live_run_target(raw, ctx.live_runs)
        if hit is None or not (ctx.remote or hit[0].is_dir()):
            continue
        if not done:
            return "live run worktree"
        wp = (run_panes or {}).get(str(hit[0]), _st.WorktreePanes())
        if reason := _unit_hold_reason(ctx, git, hit, pid, wp):
            return reason
    return ""


def finished_pane_action(
    hold: HoldContext, rec: DispatchWorktree | None, did: str, status: str
) -> str:
    """Return the hold action, or empty when a finished pane can close."""
    eff_did = rec.dispatch_id if rec else did
    if eff_did in hold.waiting:
        return "receipt"
    wt_ok = bool(rec and Path(rec.worktree).is_dir())
    if (
        status == "done"
        and eff_did not in hold.briefed
        and bool(eff_did)
        and (rec is None or (rec.status == "active" and wt_ok))
    ):
        return "receipt"
    if rec and wt_ok and clean_wait.dirty_finished_hold(hold, rec, eff_did):
        return "dirty"
    return ""
