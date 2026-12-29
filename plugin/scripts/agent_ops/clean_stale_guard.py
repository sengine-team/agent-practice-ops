"""Remove a stale worker's worktree only while it still matches what was saved."""

from __future__ import annotations

import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_archive,
    cleanup_events,
    cleanup_git,
    cleanup_guard,
    cleanup_live,
    cleanup_nested,
    dispatch_worktree,
    merge_holds,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree


# How long to let the closed pane's shell and its children exit.
EXIT_WAIT_SECONDS = 5.0
_POLL_SECONDS = 0.1
# The blockers that go away by themselves, so a kept tree may be retried.
BUSY = "a process is working in the worktree"
LOCKED = "dispatch lock busy"
RETRYABLE = (BUSY, LOCKED)


def moved(rec: DispatchWorktree | None, worktree: str, branch: str) -> bool:
    """True when the dispatch record no longer describes this tree."""
    want = ("active", worktree, branch)
    if rec is None or (rec.status, rec.worktree, rec.branch) != want:
        return True
    return not Path(rec.worktree).is_dir()


def batched(rec: DispatchWorktree, git: Runner) -> bool:
    """True when the dispatch is, or may be, in a pending verification batch."""
    members = cleanup_guard.batch_members(Path(rec.repo), git)
    return members is None or rec.dispatch_id in members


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
        return BUSY
    return ""


def _changed(rec: DispatchWorktree, ev: Evidence) -> str:
    if cleanup_nested.holds_nested_repo(Path(rec.worktree)):
        return clean_archive.kept_for_folder(rec.worktree)
    now = clean_archive.work_state(rec)
    if now is None or ev.saved is None:
        return f"worktree state unreadable{clean_archive.unsaved_note(rec.worktree)}"
    if now.head_ref != f"refs/heads/{rec.branch}":
        return "worktree is not on its branch"
    return "" if now == ev.saved else "worktree changed since it was saved"


def wait_for_exit(tree: Path) -> None:
    """Give processes in ``tree`` a bounded time to leave; holds no lock."""
    deadline = time.monotonic() + EXIT_WAIT_SECONDS
    while time.monotonic() < deadline:
        cwds = cleanup_git.proc_cwds()
        if cwds is None or not cleanup_git.path_busy(tree, cwds):
            return
        time.sleep(_POLL_SECONDS)


def _claims(rec: DispatchWorktree, ev: Evidence) -> tuple[object, ...]:
    """A cheap reading of everything another writer can change about the claim."""
    keys = (rec.dispatch_id, rec.branch)
    try:
        holds = merge_holds.load_holds(ev.state_dir)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return (None,)
    return (
        rec in dispatch_worktree.load_worktrees(ev.state_dir),
        batched(rec, ev.git),
        merge_holds.fenced(rec.dispatch_id),
        cleanup_events.briefs_readable(ev.state_dir),
        rec.dispatch_id in cleanup_events.waiting_dispatch_ids(ev.state_dir),
        tuple(h.id for h in holds if h.released is None and h.key in keys),
    )


def remove(rec: DispatchWorktree, ev: Evidence) -> str:
    """Remove the worktree and mark the record reaped; else say why it was kept."""
    with ExitStack() as locks:
        repo, busy = Path(rec.repo), ""
        try:
            locks.enter_context(
                dispatch_worktree.dispatch_lock(repo, ev.state_dir, fail_fast=True)
            )
        except BlockingIOError:
            # Check anyway: a lasting claim must not be taken for a busy lock.
            busy = LOCKED
        # The slow reads run first; the merge-hold lock only covers a recheck.
        seen = _claims(rec, ev)
        why = _blocked(rec, ev) or _claimed(rec, ev)
        why = why or _in_use(rec, ev) or _changed(rec, ev)
        if why := why or busy:
            return f"kept {rec.worktree}: {why}"
        store = merge_holds.store_path(ev.state_dir)
        locks.enter_context(merge_holds.hold_lock(store))
        if _claims(rec, ev) != seen:
            return f"kept {rec.worktree}: a record, hold or brief changed"
        # Waiting for that lock can take long enough for a late write.
        if why := _changed(rec, ev):
            return f"kept {rec.worktree}: {why}"
        # The record is updated after the removal.
        if why := dispatch_worktree.records_problem(ev.state_dir):
            return f"kept {rec.worktree}: {why}"
        args = ["worktree", "remove", "--force", rec.worktree]
        if clean_archive.run_git(args, rec.repo) is None:
            return f"could not remove {rec.worktree}"
        dispatch_worktree.finish_records(rec.dispatch_id, "reaped", ev.state_dir)
    return ""
