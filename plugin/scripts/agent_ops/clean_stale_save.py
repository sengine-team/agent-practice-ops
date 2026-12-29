"""Archive a stale worker's unlanded work and note the state that was saved."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_ops import clean_archive

if TYPE_CHECKING:
    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree


@dataclass(frozen=True)
class Saved:
    """What was archived, under which ref, and the note that says so."""

    state: clean_archive.WorkState | None
    ref: str
    note: str


def preview(git: Runner, rec: DispatchWorktree) -> str:
    with clean_archive.scratch_objects(rec) as env:
        if (state := clean_archive.work_state(rec, env)) is None:
            return f"would keep the tree{clean_archive.unsaved_note(rec.worktree)}"
        done = clean_archive.landed(git, rec, state)[1]
    if done:
        return "branch patch-equivalent to the integration branch"
    return "would archive under refs/archive/"


def save(
    git: Runner,
    rec: DispatchWorktree,
    now: float,
    prior: tuple[str, clean_archive.WorkState | None] = ("", None),
) -> Saved | None:
    """Archive unlanded work, or reuse ``prior``'s ref; None when it cannot."""
    # Read before saving, so any later edit differs from what was saved.
    state = clean_archive.work_state(rec)
    dirty, landed = clean_archive.landed(git, rec, state)
    if landed:
        return Saved(state, "", "branch patch-equivalent to the integration branch")
    ref, saved = prior
    if state == saved and clean_archive.holds(rec, ref, saved, dirty=dirty):
        return Saved(state, ref, f"work already saved at {ref}")
    ref = clean_archive.archive(rec, dirty=dirty, now=now)
    if not ref:
        return None
    what = "uncommitted changes" if dirty else "unmerged branch tip"
    return Saved(state, ref, f"{what} saved at {ref}")
