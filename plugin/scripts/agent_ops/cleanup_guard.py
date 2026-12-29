"""What a sweep reads under a repository's lock before and after removing its work."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import cleanup_events, cleanup_state, dispatch_worktree, merge_holds

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from agent_ops.commands import Runner

_PREFIX = "dispatch/"


@dataclass(frozen=True)
class Kept:
    """Dispatch IDs that keep their work, or why none may be removed."""

    ids: frozenset[str] = frozenset()
    refusal: str = ""

    def why(self, ident: str) -> str:
        if self.refusal:
            return self.refusal
        if ident in self.ids:
            return "kept by a dispatch record, batch, brief or hold"
        return "fenced for retirement" if merge_holds.fenced(ident) else ""


def batch_members(repo: Path, git: Runner) -> frozenset[str] | None:
    """Pending batch members of ``repo``; None when the ledger cannot be trusted."""
    own = repo / ".git"
    # A primary checkout keeps the ledger here, so no folder means no members.
    if own.is_dir() and not (own / "agent-ops").exists():
        return frozenset()
    return dispatch_worktree.pending_batch_dispatch_ids(repo, git)


def member_names(members: frozenset[str], state: Path | None) -> frozenset[str]:
    """Every ID, folder name and branch under which a batch member's work sits.

    A run member is a run ID, while its worktree and branch are named after the run.
    """
    names = set(members)
    for member in members:
        names |= {f"run-{member}-integration", f"run/{member}/integration"}
    if members and state is not None:
        for rec in dispatch_worktree.load_worktrees(state):
            if rec.dispatch_id in members:
                names |= {Path(rec.worktree).name, rec.branch}
    return frozenset(names)


def batch_refusals(
    git: Runner, records: Sequence[dispatch_worktree.DispatchWorktree]
) -> dict[str, str]:
    """Keep pending batch members, and all of a repository's records when unknown."""
    members = {
        repo: batch_members(Path(repo), git) for repo in {r.repo for r in records}
    }
    refused: dict[str, str] = {}
    for rec in records:
        pending = members[rec.repo]
        if pending is None:
            refused[rec.dispatch_id] = "batch ledger unreadable"
        elif rec.dispatch_id in pending:
            refused[rec.dispatch_id] = "pending verification batch"
    return refused


def _read(repo: Path, state: Path, git: Runner) -> Kept:
    tracked = cleanup_state.protected_dispatch_ids(state)
    if tracked is None:
        return Kept(refusal="dispatch worktree store unreadable")
    members = batch_members(repo, git)
    if members is None:
        return Kept(refusal="batch ledger unreadable")
    if not cleanup_events.briefs_readable(state):
        return Kept(refusal="briefs unreadable")
    try:
        holds = merge_holds.load_holds(state)
    except (merge_holds.HoldStoreError, OSError, UnicodeError):
        return Kept(refusal="merge hold store unreadable")
    held = frozenset(h.key.removeprefix(_PREFIX) for h in holds if h.released is None)
    briefed = cleanup_events.waiting_dispatch_ids(state)
    return Kept(tracked | members | briefed | held)


@contextmanager
def removal(repo: Path, state: Path, git: Runner, *, lock: bool) -> Generator[Kept]:
    """Read what ``repo`` must keep; with ``lock``, hold its locks while removing.

    Lock order is the dispatch lock, then the merge-hold lock. A busy repository
    is refused, not waited on. A preview passes ``lock=False`` and removes nothing.
    """
    with ExitStack() as locks:
        busy = False
        if lock:
            try:
                locks.enter_context(
                    dispatch_worktree.dispatch_lock(repo, state, fail_fast=True)
                )
            except BlockingIOError:
                busy = True
            else:
                store = merge_holds.store_path(state)
                locks.enter_context(merge_holds.hold_lock(store))
        yield Kept(refusal="dispatch lock busy") if busy else _read(repo, state, git)


def finish_reaped(ids: frozenset[str], repo: Path, state: Path) -> None:
    """Mark ``ids`` reaped after a fresh read; call under ``repo``'s dispatch lock."""
    if not ids:
        return
    gone = frozenset(
        rec.dispatch_id
        for rec in dispatch_worktree.load_worktrees(state)
        if rec.dispatch_id in ids
        and Path(rec.repo).resolve() == repo.resolve()
        and not Path(rec.worktree).exists()
    )
    dispatch_worktree.finish_records(gone, "reaped", state)
