"""Archive a stale worker's unlanded work and note the state that was saved."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import clean_archive, clean_receipt

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree


@dataclass(frozen=True)
class Saved:
    """What was archived, under which ref, and the note that says so."""

    state: clean_archive.WorkState | None
    ref: str
    note: str


def _landed(git: Runner, rec: DispatchWorktree) -> tuple[bool, bool]:
    dirty = clean_receipt.worktree_is_dirty(git, rec.worktree)
    return dirty, not dirty and clean_archive.patch_equivalent(git, rec)


def preview(git: Runner, rec: DispatchWorktree) -> str:
    if _landed(git, rec)[1]:
        return "branch patch-equivalent to the integration branch"
    return "would archive under refs/archive/"


def save(
    git: Runner,
    rec: DispatchWorktree,
    now: float,
    prior: tuple[str, clean_archive.WorkState | None] = ("", None),
) -> Saved | None:
    """Archive work not already landed; None when it could not be saved.

    ``prior`` is an earlier ref and the state it saved, reused while both hold.
    """
    # Read before saving, so any later edit differs from what was saved.
    state = clean_archive.work_state(rec)
    ref, saved = prior
    if ref and saved is not None and state == saved:
        args = ["rev-parse", "--verify", "--quiet", ref]
        if clean_archive.run_git(args, rec.repo) is not None:
            return Saved(state, ref, f"work already saved at {ref}")
    dirty, landed = _landed(git, rec)
    if landed:
        return Saved(state, "", "branch patch-equivalent to the integration branch")
    ref = clean_archive.archive(rec, dirty=dirty, now=now)
    if not ref:
        return None
    what = "uncommitted changes" if dirty else "unmerged branch tip"
    return Saved(state, ref, f"{what} saved at {ref}")
