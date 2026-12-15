"""Keep worker panes open while their dispatch waits on the lead or on a merge."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import briefs, clean_receipt, merge_holds, wake

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable, Mapping

    from agent_ops.clean_hold import HoldContext
    from agent_ops.clean_sweep import CleanOptions
    from agent_ops.dispatch_worktree import DispatchWorktree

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
    cmd = [
        "-C",
        rec.repo,
        "merge-base",
        "--is-ancestor",
        f"refs/heads/{rec.branch}",
        "HEAD",
    ]
    return hold.git(cmd).returncode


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


def finished_pane_action(
    hold: HoldContext, rec: DispatchWorktree | None, did: str, status: str
) -> str:
    """Return ``'receipt'``, ``'dirty'``, or ``''`` (close) for a finished pane."""
    eff_did = rec.dispatch_id if rec is not None else did
    wt_ok = rec is not None and Path(rec.worktree).is_dir()
    if (
        status == "done"
        and eff_did
        and eff_did not in hold.briefed
        and (rec is None or (rec.status == "active" and wt_ok))
    ):
        return "receipt"
    if (
        rec is not None
        and wt_ok
        and clean_receipt.worktree_is_dirty(hold.git, rec.worktree)
        and (rec.status == "active" or bool(waiting_reason(hold, rec, eff_did)))
    ):
        return "dirty"
    return ""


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
            briefs.wake_brief(briefs.add_brief(item, state_dir=sd, reuse_open=True))


def stale_report(
    root: Path, moment: float, *, dry_run: bool
) -> tuple[list[str], tuple[str, ...]]:
    """Collect stale-message lines and unreadable-receipt errors."""
    found = wake.stale_message_findings(root, now=moment)
    if not dry_run:
        wake.escalate_stale_messages(escalate=True, now=moment)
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


def build_clean_opts(
    args: argparse.Namespace, idle_d: str, nudge_d: str
) -> CleanOptions:
    """Build ``CleanOptions`` from parsed CLI arguments."""
    from agent_ops.clean_sweep import CleanOptions

    def f(k: str, d: bool = False) -> bool:
        return bool(getattr(args, k, d))

    sd, ap = f("shutdown_all"), f("apply")
    return CleanOptions(
        str(getattr(args, "session_age", "7d") or "7d"),
        f("include_done", True),
        f("include_idle"),
        str(getattr(args, "idle_grace", "") or idle_d),
        str(getattr(args, "nudge_grace", "") or nudge_d),
        f("dry_run") or (sd and not ap),
        f("force"),
        ap,
        f("host_sessions"),
        sd,
    )


def maybe_restart_oversee(
    opts: CleanOptions, rc: int, restart: Callable[[], int] | None
) -> int:
    """Start a fresh ``oversee`` session after ``--shutdown-all --apply``."""
    if not (opts.shutdown_all and not opts.dry_run and restart is not None):
        return rc
    if (r_rc := restart()) != 0:
        _ = sys.stderr.write(f"agent-ops clean: oversee restart failed ({r_rc})\n")
        return 1
    _ = sys.stdout.write(
        "clean: restarted fresh oversee waiting on owner instructions\n"
    )
    return rc
