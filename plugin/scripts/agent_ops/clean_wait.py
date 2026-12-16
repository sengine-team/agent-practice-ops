"""Keep worker panes open while their dispatch waits on the lead or on a merge."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    briefs,
    clean_idle,
    clean_receipt,
    merge_holds,
    wake,
)
from agent_ops.clean_idle_store import field as _field
from agent_ops.executor_panes import worker_error_is_current

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops.clean_hold import HoldContext
    from agent_ops.clean_sweep import Sweep
    from agent_ops.dispatch_worktree import DispatchWorktree
    from agent_ops.jsontypes import JsonObject

WAIT_EXPIRY, WAITING = "24h", "waiting on "


def load_never_merge(state_dir: Path) -> frozenset[str]:
    """Dispatch IDs and branches with an open merge hold that says never merge."""
    try:
        holds = merge_holds.load_holds(state_dir)
    except merge_holds.HoldStoreError:
        return frozenset()
    return frozenset(
        h.key for h in holds if h.released is None and "never merge" in h.reason.lower()
    )


def _merge_base_rc(hold: HoldContext, rec: DispatchWorktree) -> int:
    ref = f"refs/heads/{rec.branch}"
    return hold.git(
        ["-C", rec.repo, "merge-base", "--is-ancestor", ref, "HEAD"]
    ).returncode


def waiting_reason(hold: HoldContext, rec: DispatchWorktree | None, did: str) -> str:
    """Why a briefed dispatch still needs its pane, or empty when nothing waits."""
    if brief := hold.waiting.get(did):
        return f"{WAITING}lead: open brief {brief}"
    if rec is None or {did, rec.branch} & hold.never_merge:
        return ""
    return (
        f"{WAITING}merge: unmerged commits on {rec.branch}"
        if _merge_base_rc(hold, rec) == 1
        else ""
    )


def active_dispatch_held(
    hold: HoldContext, rec: DispatchWorktree | None, *, remote: bool
) -> bool:
    """True when an ``active`` build dispatch must keep its pane open."""
    if rec is None or rec.status != "active":
        return False
    if remote or waiting_reason(hold, rec, rec.dispatch_id):
        return True
    if not Path(rec.worktree).is_dir():
        return False
    dirty = clean_receipt.worktree_is_dirty(hold.git, rec.worktree)
    return (
        rec.dispatch_id not in hold.briefed or dirty or _merge_base_rc(hold, rec) != 0
    )


def report_expired(
    sd: Path,
    closed: Mapping[str, str],
    exp: Mapping[str, tuple[str, str]],
    *,
    dry_run: bool,
) -> None:
    """Tell each division lead which waiting worker panes closed at the limit."""
    for p in () if dry_run else sorted(closed.keys() & exp.keys()):
        note, div = exp[p]
        if div:
            item = briefs.BriefInput(
                div,
                f"clean: closed waiting worker pane {p}",
                f"agent-ops clean closed worker pane {p}: {note}.",
                "info",
            )
            brief = briefs.add_brief(item, state_dir=sd, reuse_open=True)
            body = f"Brief {brief.wake_reason().removeprefix('brief ')}"
            opts = wake.WakeOptions(key=f"brief:{brief.id}", state_dir=sd, pointer=True)
            _ = briefs.wake_brief(brief, state_dir=sd) or wake.wake_agent(
                div, body, division=div, opts=opts
            )


def stale_report(root: Path, moment: float) -> tuple[list[str], tuple[str, ...]]:
    """Collect stale-message lines and unreadable-receipt errors read-only."""
    found = wake.stale_message_findings(root, now=moment)
    errs = [x for _, x in found if "unreadable receipt" in x]
    return errs, tuple(x for _, x in found if x.startswith("message: stale"))


def handoff_oversee(
    root: Path, moment: float, closed: Mapping[str, str], *, dry_run: bool
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Notify ``oversee`` to wait on owner instructions after ``--shutdown-all``."""
    n = len(closed)
    if dry_run:
        lead = (
            (f"would hand off {n} pane(s) to oversee for review/pickup",) if n else ()
        )
        return (*lead, "would restart fresh oversee waiting on owner instructions"), ()
    body = (
        f"Shutdown-all closed {n} worker/division/oversee pane(s) while preserving "
        "all worktrees, branches, and briefs on disk. Wait on the owner's instructions "
        "before waking divisions or dispatching workers; offer to review all unfinished "
        f"work and plan cleanup through divisions. Closed panes: {', '.join(closed) or 'none'}"
    )
    opts = wake.WakeOptions(state_dir=root, key=f"shutdown-all-{int(moment)}")
    res = wake.wake_agent("oversee", body, division="oversee", opts=opts)
    errs = (f"oversee handoff failed: {res.error}",) if res.outcome == "failed" else ()
    return (f"handed off {n} pane(s) to oversee ({res.outcome})",), errs


def dirty_finished_hold(hold: HoldContext, rec: DispatchWorktree, did: str) -> bool:
    """True when a dirty finished worktree still belongs to an active or waiting dispatch."""
    return clean_receipt.worktree_is_dirty(hold.git, rec.worktree) and (
        rec.status == "active" or bool(waiting_reason(hold, rec, did))
    )


STALE_ERROR_CLOSE = "executor error over 6h; dispatch superseded or patch landed"


def stale_disposition(sweep: Sweep, row: JsonObject, agent: JsonObject) -> str:
    """Return why a current stale error should hold or close the worker pane."""
    from agent_ops.clean_hold import is_auto_reapable

    env = sweep.env
    seq = env.stale_errors.get(_field(agent, "terminal_id"))
    if (
        seq is None
        or seq != agent.get("state_change_seq")
        or agent.get("agent") != "agy"
    ):
        return ""
    ctx = env.idle_ctx
    did = clean_idle.dispatch_id_for_pane(ctx, row, agent)
    rec = clean_idle.dispatch_record_for_pane(ctx, row, agent, launch_id=did)
    if (
        rec is None
        or rec.agent != _field(agent, "name")
        or (did and rec.dispatch_id != did)
    ):
        return ""
    if not worker_error_is_current(sweep.herdr, agent):
        return ""
    if is_auto_reapable(env.hold, rec, did):
        return STALE_ERROR_CLOSE
    if rec.dispatch_id not in ctx.brief_runs:
        return "executor error over 6h; missing completion receipt"
    return ""
