"""Keep worker panes open while their dispatch waits on the lead or on a merge."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_ops import briefs, merge_holds

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_ops import dispatch_worktree
    from agent_ops.clean_hold import HoldContext

WAIT_EXPIRY = "24h"
WAITING = "waiting on "


def load_never_merge(state_dir: Path) -> frozenset[str]:
    """Dispatch IDs and branches with an open merge hold that says never merge."""
    try:
        holds = merge_holds.load_holds(state_dir)
    except merge_holds.HoldStoreError:
        return frozenset()
    return frozenset(
        h.key for h in holds if h.released is None and "never merge" in h.reason.lower()
    )


def waiting_reason(
    hold: HoldContext, record: dispatch_worktree.DispatchWorktree | None, did: str
) -> str:
    """Why a briefed dispatch still needs its pane, or empty when nothing waits.

    An open ``blocker`` or ``decision`` brief waits on the lead. Branch commits
    that the main checkout's HEAD lacks wait on a merge, unless a merge hold
    says never merge.
    """
    if brief := hold.waiting.get(did):
        return f"{WAITING}lead: open brief {brief}"
    if record is None or {did, record.branch} & hold.never_merge:
        return ""
    ref = f"refs/heads/{record.branch}"
    found = hold.git(["-C", record.repo, "merge-base", "--is-ancestor", ref, "HEAD"])
    unmerged = found.returncode == 1
    return f"{WAITING}merge: unmerged commits on {record.branch}" if unmerged else ""


def report_expired(
    state_dir: Path,
    closed: Mapping[str, str],
    expired: Mapping[str, tuple[str, str]],
    *,
    dry_run: bool,
) -> None:
    """Tell each division lead which waiting worker panes closed at the limit."""
    for pane in sorted(closed.keys() & expired.keys()) if not dry_run else ():
        note, division = expired[pane]
        if division:
            title = f"clean: closed waiting worker pane {pane}"
            text = f"agent-ops clean closed worker pane {pane}: {note}."
            item = briefs.BriefInput(division, title, text, "info")
            _ = briefs.add_brief(item, state_dir=state_dir, reuse_open=True)
