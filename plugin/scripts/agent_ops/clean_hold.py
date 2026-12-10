"""Keep dispatched worker panes open while they still have unsaved or running work.

``agent-ops clean`` would otherwise close a ``done`` or ``idle`` worker pane that is
only waiting on its own background shell or subagent, or that has edits it has not
committed yet. A held pane stays open; after a grace period with unsaved edits the
worker is prompted once to commit or file a brief.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import divisions, interactive_store

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_ops import dispatch_worktree
    from agent_ops.commands import Runner

DEFAULT_NUDGE_GRACE = "30m"
_NUDGED_FILE = "clean-held.json"
_FOOTER_LINES = 12
_BACKGROUND_RE = re.compile(
    r"\b\d+ (?:shells?|monitors?|local agents?"
    r"|background (?:tasks?|terminals?|agents?|jobs?|shells?|processes))\b"
    r"|\bshells? still running\b"
    r"|\bwaiting for \d+ background\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class HoldContext:
    """Runners, prompt history, and nudge cutoff for one ``clean`` sweep."""

    herdr: Runner
    git: Runner
    nudged: Mapping[str, str]
    nudge_cutoff: float
    dry_run: bool
    briefed: frozenset[str] = frozenset()


def shows_background_work(visible: str) -> bool:
    """True when a pane's visible footer reports a running background task.

    Claude shows ``1 shell``, ``1 monitor`` or ``2 background tasks``; Codex shows
    ``1 background terminal running``. Only the last lines are checked, so text in
    the transcript above the footer does not count.
    """
    lines = [line for line in visible.splitlines() if line.strip()]
    return _BACKGROUND_RE.search("\n".join(lines[-_FOOTER_LINES:])) is not None


def pane_shows_background_work(herdr: Runner, pane_id: str) -> bool:
    """Read the pane's visible screen and check its footer for background work."""
    res = herdr(["agent", "read", pane_id, "--source", "visible"])
    return res.returncode == 0 and shows_background_work(res.stdout)


def has_unsaved_work(git: Runner, record: dispatch_worktree.DispatchWorktree) -> bool:
    """True when the worktree has tracked edits and no commit since its base."""
    wt = record.worktree
    if not record.base_commit or not Path(wt).is_dir():
        return False
    ahead = git(["-C", wt, "rev-list", "--count", f"{record.base_commit}..HEAD"])
    if ahead.returncode != 0 or ahead.stdout.strip() != "0":
        return False
    dirty = git(["-C", wt, "status", "--porcelain", "--untracked-files=no"])
    return dirty.returncode == 0 and bool(dirty.stdout.strip())


def nudge_message(record: dispatch_worktree.DispatchWorktree) -> str:
    """One-line prompt asking an idle worker to commit or file a brief."""
    return (
        f"agent-ops clean: this pane has been idle with uncommitted changes in "
        f"{record.worktree} and no commit on {record.branch} since dispatch. "
        f"Commit your work, or file a brief with `agent-ops brief add --division "
        f"{record.division} --run {record.dispatch_id} --severity blocker --title "
        f'"<short>" --summary "<what is left>"`. The pane stays open until then.'
    )


def send_nudge(
    hold: HoldContext, pane_id: str, record: dispatch_worktree.DispatchWorktree
) -> str:
    """Prompt the worker in ``pane_id``; empty string on success, else the error."""
    res = hold.herdr(["agent", "prompt", pane_id, nudge_message(record)])
    if res.returncode == 0:
        return ""
    return f"{pane_id}: prompt failed: {(res.stderr or res.stdout).strip()}"


@dataclass(frozen=True)
class HoldVerdict:
    """Whether to keep a pane open, and the dispatch it was prompted about."""

    held: bool
    prompted_for: str = ""
    prompted_now: bool = False
    error: str = ""


def _hold_reason(
    hold: HoldContext, record: dispatch_worktree.DispatchWorktree | None, pane_id: str
) -> tuple[bool, dispatch_worktree.DispatchWorktree | None]:
    """Return ``(held, record)``; ``record`` is set only for unsaved dispatch work."""
    ended = record is not None and (
        record.status != "active"
        or record.dispatch_id in hold.briefed
        or not Path(record.worktree).is_dir()
    )
    if ended:
        return False, None
    if pane_shows_background_work(hold.herdr, pane_id):
        return True, None
    if record is not None and has_unsaved_work(hold.git, record):
        return True, record
    return False, None


def judge(
    hold: HoldContext,
    record: dispatch_worktree.DispatchWorktree | None,
    pane_id: str,
    since: float,
) -> HoldVerdict:
    """Decide whether a closable live worker pane stays open, prompting it once.

    A pane whose dispatch has ended, has filed a brief, or whose worktree is gone is
    never held. A pane
    showing background work is held. A pane with unsaved dispatch work is held and,
    once idle since before the nudge cutoff, prompted a single time.
    """
    held, unsaved = _hold_reason(hold, record, pane_id)
    if unsaved is None:
        return HoldVerdict(held=held)
    did = unsaved.dispatch_id
    if hold.nudged.get(pane_id) == did:
        return HoldVerdict(held=True, prompted_for=did)
    if since > hold.nudge_cutoff or hold.dry_run:
        return HoldVerdict(held=True)
    err = send_nudge(hold, pane_id, unsaved)
    return HoldVerdict(True, "" if err else did, not err, err)


@dataclass
class HoldTally:
    """Panes held and prompted during one sweep, and prompt records to keep."""

    held: list[str] = field(default_factory=list)
    prompted: list[str] = field(default_factory=list)
    prompted_for: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def add(self, pane_id: str, verdict: HoldVerdict) -> bool:
        """Record ``verdict`` for ``pane_id``; return whether the pane is held."""
        if verdict.error:
            self.errors.append(verdict.error)
        if verdict.prompted_for:
            self.prompted_for[pane_id] = verdict.prompted_for
        if verdict.prompted_now:
            self.prompted.append(pane_id)
        if verdict.held:
            self.held.append(pane_id)
        return verdict.held

    def save(
        self, state_dir: Path, previous: Mapping[str, str], live: set[str]
    ) -> None:
        """Persist prompt records for panes that still exist, when they changed."""
        kept = {pid: did for pid, did in previous.items() if pid in live}
        merged = {**kept, **self.prompted_for}
        if merged != previous:
            save_nudged(state_dir, merged)


def load_nudged(state_dir: Path) -> dict[str, str]:
    """Read ``{pane_id: dispatch_id}`` for workers already prompted once."""
    return {
        pid: did
        for row in divisions.read_json_list(state_dir / _NUDGED_FILE)
        if (pid := interactive_store.str_field(row, "pane_id"))
        and (did := interactive_store.str_field(row, "dispatch_id"))
    }


def save_nudged(state_dir: Path, nudged: Mapping[str, str]) -> None:
    """Atomically persist prompted worker panes under a file lock."""
    target = state_dir / _NUDGED_FILE
    payload = [
        {"pane_id": pid, "dispatch_id": did} for pid, did in sorted(nudged.items())
    ]
    with divisions.file_lock(target):
        divisions.write_json_list(target, payload)
