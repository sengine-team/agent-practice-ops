"""Keep active worker panes open while they have running work or lack a receipt."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import (
    clean_receipt,
    clean_synthetic,
    clean_wait,
    divisions,
    interactive_store,
    stop_defer,
    wake,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from agent_ops import dispatch_worktree
    from agent_ops.clean_idle_store import IdleEntry
    from agent_ops.commands import Runner

type _DWT = dispatch_worktree.DispatchWorktree
type _AutoCheck = Callable[[_DWT | None, str, Mapping[str, str]], bool]
type _CwdFilter = Callable[[_DWT | None, str, tuple[str, ...]], tuple[str, ...]]


def _default_cwds(rec: _DWT | None, _d: str, cwds: tuple[str, ...]) -> tuple[str, ...]:
    return (*cwds, rec.worktree if rec else "")


DEFAULT_NUDGE_GRACE, _NUDGED_FILE = "30m", "clean-held.json"


@dataclass(frozen=True)
class HoldContext:
    """Runners, prompt history, and nudge cutoff for one ``clean`` sweep."""

    herdr: Runner
    git: Runner
    nudged: Mapping[str, str]
    nudge_cutoff: float
    dry_run: bool
    state_dir: Path
    briefed: frozenset[str] = frozenset()
    waiting: Mapping[str, str] = field(default_factory=dict[str, str])
    never_merge: frozenset[str] = frozenset()
    wait_cutoff: float = float("-inf")
    cwd_filter: _CwdFilter = _default_cwds
    auto_reap: _AutoCheck | None = None
    receipt_cutoff: float = float("-inf")
    orphan_receipt_cutoff: float = float("-inf")
    index_git: clean_synthetic.IndexGit | None = None
    filed: set[str] = field(default_factory=set[str])
    receipts: dict[str, clean_synthetic.Queued] = field(
        default_factory=dict[str, "clean_synthetic.Queued"]
    )


def is_auto_reapable(hold: HoldContext, rec: _DWT | None, did: str) -> bool:
    return hold.auto_reap is not None and hold.auto_reap(rec, did, hold.waiting)


shows_background_work = stop_defer.shows_background_work
pane_shows_background_work = stop_defer.pane_shows_background_work


def nudge_message(record: dispatch_worktree.DispatchWorktree) -> str:
    """One-line prompt asking an idle worker to commit or file a brief."""
    return (
        f"agent-ops clean: this pane has been idle with uncommitted changes in {record.worktree}. "
        f"Commit and verify your work, then file a brief with `agent-ops brief add --division {record.division} "
        f'--run {record.dispatch_id} --severity info --title "<short>" --summary "<gate result>"`. Use `blocker` if work is blocked.'
    )


def send_nudge(
    hold: HoldContext, pane_id: str, record: dispatch_worktree.DispatchWorktree
) -> str:
    """Queue one durable idle-only worker nudge; empty string on success, else error."""
    did, target = record.dispatch_id, pane_id or record.agent
    opts = wake.WakeOptions(
        key=f"clean:{did}", state_dir=hold.state_dir, herdr=hold.herdr
    )
    res = wake.send_worker_message(
        target, "Commit uncommitted worker changes", nudge_message(record), opts
    )
    return (
        ""
        if res.outcome == "queued"
        else f"{pane_id}: nudge failed: {res.detail or res.outcome}"
    )


@dataclass(frozen=True)
class HoldVerdict:
    """Whether to keep a pane open, why, and the dispatch it was prompted about."""

    held: bool
    reason: str = ""
    prompted_for: str = ""
    prompted_now: bool = False
    error: str = ""
    expired: tuple[str, str] = ("", "")


def has_live_work(herdr: Runner, pane_id: str) -> bool:
    """True when the pane's footer shows background work or it has a live child."""
    bg = pane_shows_background_work(herdr, pane_id)
    return bg or clean_receipt.pane_has_live_children(herdr, pane_id)


def _hold_reason(
    hold: HoldContext, rec: _DWT | None, dispatch_id: str = ""
) -> tuple[str, _DWT | None]:
    """Return ``(reason, record)``; ``record`` is set only for unsaved dispatch work."""
    did = rec.dispatch_id if rec else dispatch_id
    if not did:
        return "", None
    gone = rec is not None and not Path(rec.worktree).is_dir()
    if did in hold.briefed or (rec and (rec.status != "active" or gone)):
        return clean_wait.waiting_reason(hold, rec, did), None
    dirty = rec and clean_receipt.worktree_is_dirty(hold.git, rec.worktree)
    return clean_synthetic.MISSING_RECEIPT, rec if dirty else None


def judge(
    hold: HoldContext, rec: _DWT | None, pid: str, entry: IdleEntry, did_arg: str = ""
) -> HoldVerdict:
    """Decide whether a live worker pane stays open or closes past wait expiry."""
    reason, unsaved = _hold_reason(hold, rec, did_arg)
    if (done := clean_synthetic.expire(hold, rec, pid, entry, reason)) is not None:
        return done
    if unsaved is None:
        return HoldVerdict(held=bool(reason), reason=reason)
    did = unsaved.dispatch_id
    if hold.nudged.get(pid) == did:
        return HoldVerdict(held=True, reason=reason, prompted_for=did)
    if entry.since > hold.nudge_cutoff or hold.dry_run:
        return HoldVerdict(held=True, reason=reason)
    err = send_nudge(hold, pid, unsaved)
    return HoldVerdict(True, reason, "" if err else did, not err, err)


@dataclass
class HoldTally:
    """Panes held and prompted during one sweep, and prompt records to keep."""

    held: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    prompted: list[str] = field(default_factory=list)
    prompted_for: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    expired: dict[str, tuple[str, str]] = field(default_factory=dict)

    def hold_pane(self, pane_id: str, reason: str) -> None:
        """Record a pane skipped without running dispatch-nudge logic."""
        self.held.append(pane_id)
        self.reasons[pane_id] = reason

    def add(self, pane_id: str, verdict: HoldVerdict) -> bool:
        """Record ``verdict`` for ``pane_id``; return whether the pane is held."""
        if verdict.error:
            self.errors.append(verdict.error)
        if verdict.prompted_for:
            self.prompted_for[pane_id] = verdict.prompted_for
        if verdict.prompted_now:
            self.prompted.append(pane_id)
        if verdict.expired[0]:
            self.expired[pane_id] = verdict.expired
        if verdict.held:
            self.hold_pane(pane_id, verdict.reason or "held")
        return verdict.held

    def close_reason(self, pane_id: str, reason: str) -> str:
        """Add the expiry note to ``reason`` when a waiting pane is closing."""
        note = self.expired.get(pane_id, ("", ""))[0]
        return f"{reason}; {note}" if note else reason

    def save(self, state_dir: Path, prev: Mapping[str, str], live: set[str]) -> None:
        """Persist prompt records for panes that still exist, when they changed."""
        merged = {**{p: d for p, d in prev.items() if p in live}, **self.prompted_for}
        if merged != prev:
            save_nudged(state_dir, merged)


def load_nudged(state_dir: Path) -> dict[str, str]:
    """Read ``{pane_id: dispatch_id}`` for workers already prompted once."""
    f = interactive_store.str_field
    rows = divisions.read_json_list(state_dir / _NUDGED_FILE)
    return {p: d for r in rows if (p := f(r, "pane_id")) and (d := f(r, "dispatch_id"))}


def save_nudged(state_dir: Path, nudged: Mapping[str, str]) -> None:
    """Atomically persist prompted worker panes under a file lock."""
    target = state_dir / _NUDGED_FILE
    with divisions.file_lock(target):
        divisions.write_json_list(
            target,
            [{"pane_id": p, "dispatch_id": d} for p, d in sorted(nudged.items())],
        )
