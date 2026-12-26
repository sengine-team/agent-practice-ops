"""Check local worktree evidence again after dirty reporting and before pane closure."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_checkout,
    clean_idle,
    clean_receipt,
    clean_sessions,
    clean_synthetic,
    clean_wait,
)
from agent_ops.clean_idle_store import field

if TYPE_CHECKING:
    from agent_ops.clean_idle_store import IdleContext
    from agent_ops.clean_sweep import Sweep
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject


def _read_only_repo(ctx: IdleContext, row: JsonObject, agent: JsonObject | None) -> str:
    pid = field(row, "pane_id")
    did = ctx.dispatch_by_pane.get(pid, "")
    if not did or Path(did).name != did:
        return ""
    path = ctx.state_dir / "dispatches" / f"{did}.json"
    try:
        launch = clean_sessions.read_obj(path)
    except UnicodeError:
        return ""
    if launch is None:
        return ""
    who = field(agent, "name") or field(row, "name")
    bound = launch.get("dispatch_id") == did and launch.get("pane") == pid
    local = launch.get("machine", "") in ("", "local")
    matches_agent = not who or launch.get("agent") == who
    read_only = (
        launch.get("mode") in ("review", "investigate")
        and launch.get("write_paths") == []
    )
    if bound and local and matches_agent and read_only:
        return field(launch, "repo")
    return ""


def _dispatch_reason(sweep: Sweep, rec: DispatchWorktree, pid: str) -> str:
    hold = sweep.env.hold
    if issue := clean_checkout.worktree_reason(hold.git, rec):
        if pid in hold.receipts and not sweep.opts.dry_run:
            _ = clean_synthetic.file_receipt(hold, pid, retained=True)
        return issue
    if rec.status == "merged" and clean_receipt.pane_has_live_children(
        sweep.herdr, pid, require_evidence=True
    ):
        return "cannot verify merged pane is idle"
    return ""


def refusal(
    sweep: Sweep, row: JsonObject, agent: JsonObject | None, reason: str
) -> str:
    if reason == clean_wait.STALE_ERROR_CLOSE and not clean_receipt.executor_can_close(
        sweep.herdr, agent
    ):
        return "executor pane failed final safety checks"
    if sweep.opts.force or sweep.env.machine:
        return ""
    ctx, git = sweep.env.idle_ctx, sweep.env.hold.git
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    rec = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    if rec and (issue := _dispatch_reason(sweep, rec, field(row, "pane_id"))):
        return issue
    cwds = clean_idle.pane_cwds(row, agent)
    dirty = any(
        clean_checkout.dirty_checkout(git, cwd)
        for cwd in cwds
        if rec is None or cwd != rec.worktree
    )
    if not dirty:
        return ""
    repo = _read_only_repo(ctx, row, agent) if rec is None else ""
    if repo and clean_checkout.primary_checkout(git, repo, cwds):
        return ""
    return "uncommitted worktree changes"
