"""Track worktrees whose pane is being closed, and tell the lead once.

A kept entry is retried only while a lingering process was the sole blocker.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops import (
    clean_archive,
    clean_stale_guard,
    clean_stale_save,
    clean_stale_store,
    cleanup_events,
    dispatch_worktree,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_ops.commands import Runner
    from agent_ops.dispatch_worktree import DispatchWorktree

    type Notify = Callable[[str, str, str], object]

_FAILED = "clean-retry-errors.json"


@dataclass(frozen=True)
class Sweeper:
    """What a retry needs from the current sweep."""

    state_dir: Path
    git: Runner
    herdr: Runner
    now: float
    reapable: Callable[[DispatchWorktree], bool]
    notify: Notify


def send(division: str, key: str, body: str, notify: Notify) -> bool:
    """Tell ``division``'s lead, or Oversee when that cannot be queued."""
    fallback = clean_stale_store.FALLBACK
    leads = dict.fromkeys((division or fallback, fallback))
    return any(notify(lead, key, body) is not False for lead in leads)


def _settle(
    state_dir: Path, item: clean_stale_store.Kept, division: str, notify: Notify
) -> clean_stale_store.Kept:
    """Send any pending notice; keep the entry only while something is left to do."""
    if text := clean_stale_store.owing(item):
        # The lead's queue drops a repeated key, so the key names this exact text.
        key = f"clean-reap:{item.dispatch}:{sha256(text.encode()).hexdigest()[:16]}"
        if send(division, key, text, notify):
            item = replace(item, body="", owed="")
    clean_stale_store.put(
        state_dir,
        item.dispatch,
        item if item.retry or item.closing or clean_stale_store.owing(item) else None,
    )
    return item


def keep(
    state_dir: Path,
    rec: DispatchWorktree,
    item: clean_stale_store.Kept,
    *,
    why: str,
    notify: Notify,
) -> None:
    """Report a tree that was not removed; retry only past a lingering process."""
    retry = why.endswith(clean_stale_guard.RETRYABLE)
    saved = f"Work saved at {item.ref}." if item.ref else "Nothing needed saving."
    after = (
        "Later sweeps retry the removal while nothing else changes."
        if retry
        else "agent-ops will not retry; the record stays open."
    )
    body = (
        f"agent-ops clean closed the stale worker pane for {rec.dispatch_id} but "
        f"{why}. {saved} Repository: {rec.repo}. {after}"
    )
    # A second pane of an already reported, still retrying tree adds no news.
    body = "" if retry and item.told else body
    item = replace(item, retry=retry, closing=False, body=body)
    _ = _settle(state_dir, item, rec.division, notify)


def report_removed(
    state_dir: Path,
    rec: DispatchWorktree,
    item: clean_stale_store.Kept,
    *,
    how: str,
    notify: Notify,
) -> None:
    """Name the archive ref of a removed tree, until that notice is delivered."""
    body = (
        f"agent-ops clean {how}. Work saved at {item.ref} in {rec.repo}; restore "
        f"with `git -C {rec.repo} worktree add <dir> {item.ref}`."
        f"{clean_archive.saved_note(rec.repo, item.ref)}"
    )
    item = replace(
        item,
        retry=False,
        closing=False,
        body=body if item.ref else "",
    )
    _ = _settle(state_dir, item, rec.division, notify)


def _retry_one(
    sweep: Sweeper, rec: DispatchWorktree, item: clean_stale_store.Kept
) -> str:
    """Remove an unchanged tree; anything but a lingering process ends retrying."""
    now = clean_archive.work_state(rec)
    if now is None or item.saved is None:
        note = clean_archive.unsaved_note(rec.worktree)
        why = f"kept {rec.worktree}: its state cannot be read{note}"
    elif now != item.saved:
        found = clean_stale_save.save(sweep.git, rec, sweep.now)
        item = replace(item, ref="" if found is None else found.ref)
        lost = " and could not be archived" if found is None else ""
        why = f"kept {rec.worktree}: it changed since it was saved{lost}"
    else:
        evidence = clean_stale_guard.Evidence(
            sweep.state_dir,
            sweep.git,
            sweep.herdr,
            "",
            item.saved,
            lambda: sweep.reapable(rec),
        )
        why = clean_stale_guard.remove(rec, evidence)
        if not why:
            how = f"removed {rec.worktree} for {rec.dispatch_id} on a retry"
            report_removed(sweep.state_dir, rec, item, how=how, notify=sweep.notify)
        if not why or why.endswith(clean_stale_guard.RETRYABLE):
            return why
    keep(sweep.state_dir, rec, item, why=why, notify=sweep.notify)
    return why


def _retry_item(
    sweep: Sweeper, rec: DispatchWorktree | None, item: clean_stale_store.Kept
) -> str:
    """Send what is pending, then retry if the record still describes this tree."""
    division = "" if rec is None else rec.division
    item = _settle(sweep.state_dir, item, division, sweep.notify)
    if not (item.retry or item.closing):
        return ""
    if rec is None or clean_stale_guard.moved(rec, item.worktree, item.branch):
        item = replace(item, retry=False, closing=False)
        _ = _settle(sweep.state_dir, item, division, sweep.notify)
        return ""
    if not item.retry:
        return ""
    # A notice still unsent is owed; this retry may write a new one.
    item = replace(item, owed=clean_stale_store.owing(item), body="")
    return _retry_one(sweep, rec, item)


def retry(sweep: Sweeper) -> list[str]:
    """Deliver pending notices and retry; return why each tree is still kept."""
    if clean_stale_store.alert_damaged(sweep.state_dir, sweep.notify):
        return ["unreadable stale worktree store"]
    records = {
        r.dispatch_id: r for r in dispatch_worktree.load_worktrees(sweep.state_dir)
    }
    errors: list[str] = []
    failed: dict[str, str] = {}
    for dispatch, item in clean_stale_store.load(sweep.state_dir).items():
        try:
            why = _retry_item(sweep, records.get(dispatch), item)
        except Exception:  # one broken tree must not stop the rest of the sweep
            logging.getLogger(__name__).exception(
                "retry of kept worktree %s failed", dispatch
            )
            why = "retry failed; see the log"
            failed[f"clean-retry-failed:{dispatch}"] = (
                f"agent-ops clean could not retry the kept worktree for {dispatch}; "
                "see the sweep log."
            )
        if why:
            errors.append(f"{dispatch}: {why}")
    clean_stale_store.alert_once(sweep.state_dir / _FAILED, failed, sweep.notify)
    return errors


def alert_damaged_briefs(state_dir: Path, notify: Notify) -> None:
    """Alert once for each damaged brief file, which stops worktree cleanup."""
    found = {
        f"briefs-damaged:{path}": (
            f"agent-ops clean cannot read the brief file {path} "
            f"(changed {path.stat().st_mtime_ns}). No worktree is removed on "
            "this machine until it is repaired."
        )
        for path in cleanup_events.damaged_briefs(state_dir)
    }
    clean_stale_store.alert_once(state_dir / "clean-damaged-briefs.json", found, notify)
