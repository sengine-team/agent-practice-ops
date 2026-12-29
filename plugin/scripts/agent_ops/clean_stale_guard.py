"""Remove a stale worker's worktree only while it still matches what was saved."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_archive,
    clean_receipt,
    cleanup_events,
    cleanup_git,
    cleanup_guard,
    cleanup_live,
    dispatch_worktree,
    merge_holds,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree


@dataclass(frozen=True)
class Saved:
    """What was archived, under which ref, and the note that says so."""

    state: clean_archive.WorkState | None
    ref: str
    note: str


def batched(rec: DispatchWorktree, git: Runner) -> bool:
    """True when the dispatch is, or may be, in a pending verification batch."""
    members = cleanup_guard.batch_members(Path(rec.repo), git)
    return members is None or rec.dispatch_id in members


def _landed(git: Runner, rec: DispatchWorktree) -> tuple[bool, bool]:
    dirty = clean_receipt.worktree_is_dirty(git, rec.worktree)
    return dirty, not dirty and clean_archive.patch_equivalent(git, rec)


def preview(git: Runner, rec: DispatchWorktree) -> str:
    if _landed(git, rec)[1]:
        return "branch patch-equivalent to the integration branch"
    return "would archive under refs/archive/"


def save(git: Runner, rec: DispatchWorktree, now: float) -> Saved | None:
    """Archive work not already landed; None when it could not be saved."""
    # Read before saving, so any later edit differs from what was saved.
    state = clean_archive.work_state(rec)
    dirty, landed = _landed(git, rec)
    if landed:
        return Saved(state, "", "branch patch-equivalent to the integration branch")
    ref = clean_archive.archive(rec, dirty=dirty, now=now)
    if not ref:
        return None
    what = "uncommitted changes" if dirty else "unmerged branch tip"
    return Saved(state, ref, f"{what} saved at {ref}")


@dataclass(frozen=True)
class Evidence:
    """Where to read the current facts, and the worktree state that was saved."""

    state_dir: Path
    git: Runner
    herdr: Runner
    closed_pane: str
    saved: clean_archive.WorkState | None
    reapable: Callable[[], bool]


def _blocked(rec: DispatchWorktree, ev: Evidence) -> str:
    """Why the record, batch ledger or fence no longer allow removal."""
    why = ""
    if rec not in dispatch_worktree.load_worktrees(ev.state_dir):
        why = "dispatch record changed"
    elif batched(rec, ev.git):
        why = "pending or unreadable verification batch"
    elif merge_holds.fenced(rec.dispatch_id):
        why = "fenced for retirement"
    elif not cleanup_events.briefs_readable(ev.state_dir):
        why = "briefs unreadable"
    return why


def _claimed(rec: DispatchWorktree, ev: Evidence) -> str:
    """Why an open hold or brief still claims the worktree."""
    try:
        holds = merge_holds.load_holds(ev.state_dir)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return "merge hold store unreadable"
    keys = (rec.dispatch_id, rec.branch)
    briefed = rec.dispatch_id in cleanup_events.waiting_dispatch_ids(ev.state_dir)
    held = any(h.released is None and h.key in keys for h in holds)
    # Only a proven successor or landed branch outranks an open hold or brief.
    return "open merge hold or brief" if (held or briefed) and not ev.reapable() else ""


def _in_use(rec: DispatchWorktree, ev: Evidence) -> str:
    """Why a live worker or process may still be using the worktree."""
    live = cleanup_live.live_herdr(ev.herdr, frozenset({ev.closed_pane}))
    if live is None:
        return "herdr unavailable"
    by_pane, _ = cleanup_live.load_dispatch_launches(ev.state_dir)
    if rec.agent in live.agents or any(
        by_pane.get(pane) == rec.dispatch_id for pane in live.pane_ids
    ):
        return "live worker pane or agent"
    proc = cleanup_git.proc_cwds()
    cwds = None if proc is None else (*proc, *live.cwds)
    if cleanup_git.path_busy(Path(rec.worktree), cwds):
        return "a process is working in the worktree"
    return ""


def _changed(rec: DispatchWorktree, ev: Evidence) -> str:
    now = clean_archive.work_state(rec)
    if now is None or ev.saved is None:
        return "worktree state unreadable"
    if now.head_ref != f"refs/heads/{rec.branch}":
        return "worktree is not on its branch"
    return "" if now == ev.saved else "worktree changed since it was saved"


def remove(rec: DispatchWorktree, ev: Evidence) -> str:
    """Remove the worktree and mark the record reaped; else say why it was kept."""
    with ExitStack() as locks:
        repo = Path(rec.repo)
        try:
            locks.enter_context(
                dispatch_worktree.dispatch_lock(repo, ev.state_dir, fail_fast=True)
            )
        except BlockingIOError:
            return f"kept {rec.worktree}: dispatch lock busy"
        store = merge_holds.store_path(ev.state_dir)
        locks.enter_context(merge_holds.hold_lock(store))
        why = _blocked(rec, ev) or _claimed(rec, ev)
        if why := why or _in_use(rec, ev) or _changed(rec, ev):
            return f"kept {rec.worktree}: {why}"
        args = ["worktree", "remove", "--force", rec.worktree]
        if clean_archive.run_git(args, rec.repo) is None:
            return f"could not remove {rec.worktree}"
        dispatch_worktree.finish_records(rec.dispatch_id, "reaped", ev.state_dir)
    return ""
